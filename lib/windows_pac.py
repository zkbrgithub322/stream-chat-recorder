"""Resolve Windows PAC and WPAD proxy settings through WinHTTP without third-party JS engines."""

from collections import deque
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import ipaddress
import os
import threading
from urllib.parse import urlsplit


_WINHTTP_ACCESS_TYPE_NO_PROXY = 1
_WINHTTP_FLAG_ASYNC = 0x10000000
_WINHTTP_AUTOPROXY_AUTO_DETECT = 0x00000001
_WINHTTP_AUTOPROXY_CONFIG_URL = 0x00000002
_WINHTTP_AUTO_DETECT_TYPE_DHCP = 0x00000001
_WINHTTP_AUTO_DETECT_TYPE_DNS_A = 0x00000002

_WINHTTP_CALLBACK_STATUS_HANDLE_CLOSING = 0x00000800
_WINHTTP_CALLBACK_STATUS_REQUEST_ERROR = 0x00200000
_WINHTTP_CALLBACK_STATUS_GETPROXYFORURL_COMPLETE = 0x01000000
_WINHTTP_CALLBACK_FLAG_ALL_NOTIFICATIONS = 0xFFFFFFFF

_ERROR_IO_PENDING = 997
_SCHEME_HTTP = 1
_SCHEME_HTTPS = 2
_SCHEME_SOCKS = 4

_CALLBACK_LOCK = threading.Lock()
_RETAINED_CALLBACKS = deque(maxlen=32)


@dataclass(frozen=True)
class WindowsIEProxyConfig:
    auto_detect: bool
    auto_config_url: str | None
    proxy: str | None
    proxy_bypass: str | None


@dataclass(frozen=True)
class PacResolution:
    proxies: tuple[str, ...]
    direct: bool
    resolved: bool


class _WINHTTP_CURRENT_USER_IE_PROXY_CONFIG(ctypes.Structure):
    _fields_ = [
        ("fAutoDetect", wintypes.BOOL),
        ("lpszAutoConfigUrl", ctypes.c_void_p),
        ("lpszProxy", ctypes.c_void_p),
        ("lpszProxyBypass", ctypes.c_void_p),
    ]


class _WINHTTP_AUTOPROXY_OPTIONS(ctypes.Structure):
    _fields_ = [
        ("dwFlags", wintypes.DWORD),
        ("dwAutoDetectFlags", wintypes.DWORD),
        ("lpszAutoConfigUrl", wintypes.LPCWSTR),
        ("lpvReserved", ctypes.c_void_p),
        ("dwReserved", wintypes.DWORD),
        ("fAutoLogonIfChallenged", wintypes.BOOL),
    ]


class _WINHTTP_PROXY_RESULT_ENTRY(ctypes.Structure):
    _fields_ = [
        ("fProxy", wintypes.BOOL),
        ("fBypass", wintypes.BOOL),
        ("ProxyScheme", ctypes.c_int),
        ("pwszProxy", wintypes.LPWSTR),
        ("ProxyPort", wintypes.WORD),
    ]


class _WINHTTP_PROXY_RESULT(ctypes.Structure):
    _fields_ = [
        ("cEntries", wintypes.DWORD),
        ("pEntries", ctypes.POINTER(_WINHTTP_PROXY_RESULT_ENTRY)),
    ]


if os.name == "nt":
    _STATUS_CALLBACK_TYPE = ctypes.WINFUNCTYPE(
        None, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD
    )
else:  # pragma: no cover - non-Windows placeholder
    _STATUS_CALLBACK_TYPE = None


def _bind_winhttp():
    winhttp = ctypes.WinDLL("winhttp", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p

    winhttp.WinHttpGetIEProxyConfigForCurrentUser.argtypes = [ctypes.POINTER(_WINHTTP_CURRENT_USER_IE_PROXY_CONFIG)]
    winhttp.WinHttpGetIEProxyConfigForCurrentUser.restype = wintypes.BOOL

    winhttp.WinHttpOpen.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    winhttp.WinHttpOpen.restype = ctypes.c_void_p

    winhttp.WinHttpCloseHandle.argtypes = [ctypes.c_void_p]
    winhttp.WinHttpCloseHandle.restype = wintypes.BOOL

    winhttp.WinHttpSetTimeouts.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    winhttp.WinHttpSetTimeouts.restype = wintypes.BOOL

    winhttp.WinHttpCreateProxyResolver.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    winhttp.WinHttpCreateProxyResolver.restype = wintypes.DWORD

    winhttp.WinHttpGetProxyForUrlEx.argtypes = [
        ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(_WINHTTP_AUTOPROXY_OPTIONS), ctypes.c_void_p
    ]
    winhttp.WinHttpGetProxyForUrlEx.restype = wintypes.DWORD

    winhttp.WinHttpGetProxyResult.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WINHTTP_PROXY_RESULT)]
    winhttp.WinHttpGetProxyResult.restype = wintypes.DWORD

    winhttp.WinHttpFreeProxyResult.argtypes = [ctypes.POINTER(_WINHTTP_PROXY_RESULT)]
    winhttp.WinHttpFreeProxyResult.restype = None

    winhttp.WinHttpSetStatusCallback.argtypes = [
        ctypes.c_void_p, _STATUS_CALLBACK_TYPE, wintypes.DWORD, ctypes.c_void_p
    ]
    winhttp.WinHttpSetStatusCallback.restype = ctypes.c_void_p
    return winhttp, kernel32


def get_windows_ie_proxy_config():
    """Read current-user WinHTTP IE proxy config and free returned buffers."""
    if os.name != "nt":
        return None
    try:
        winhttp, kernel32 = _bind_winhttp()
    except (OSError, AttributeError):
        return None

    cfg = _WINHTTP_CURRENT_USER_IE_PROXY_CONFIG()
    try:
        if not winhttp.WinHttpGetIEProxyConfigForCurrentUser(ctypes.byref(cfg)):
            return None
        return WindowsIEProxyConfig(
            auto_detect=bool(cfg.fAutoDetect),
            auto_config_url=ctypes.wstring_at(cfg.lpszAutoConfigUrl) if cfg.lpszAutoConfigUrl else None,
            proxy=ctypes.wstring_at(cfg.lpszProxy) if cfg.lpszProxy else None,
            proxy_bypass=ctypes.wstring_at(cfg.lpszProxyBypass) if cfg.lpszProxyBypass else None,
        )
    finally:
        for ptr in (cfg.lpszAutoConfigUrl, cfg.lpszProxy, cfg.lpszProxyBypass):
            if ptr:
                kernel32.GlobalFree(ptr)


def _format_pac_host(raw_host):
    if not isinstance(raw_host, str):
        return None
    host = raw_host.strip()
    if not host or any(ch.isspace() for ch in host) or "/" in host or "\\" in host or "@" in host:
        return None
    if "[" in host or "]" in host:
        if not (host.startswith("[") and host.endswith("]")):
            return None
        inner = host[1:-1]
        try:
            ipaddress.IPv6Address(inner)
        except ValueError:
            return None
        return f"[{inner}]"
    if ":" in host:
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            return None
        return f"[{host}]"
    return host


def parse_winhttp_proxy_entries(raw_entries):
    """Normalize WinHttpGetProxyResult entries into (proxy_urls, direct_flag).

    Handles Windows WinHTTP quirks where SOCKS directives embed a version token
    prefix (such as '5 127.0.0.1' for SOCKS5 or '5 [' on malformed IPv6) inside pwszProxy.
    """
    proxies = []
    seen = set()
    for f_proxy, f_bypass, scheme, host_text, port in raw_entries:
        if not f_proxy and f_bypass:
            return tuple(proxies), True
        if not f_proxy or not host_text:
            continue

        if scheme == _SCHEME_HTTP:
            schemes = ("http",)
            raw_host = host_text
            default_port = 80
        elif scheme == _SCHEME_HTTPS:
            schemes = ("https",)
            raw_host = host_text
            default_port = 443
        elif scheme == _SCHEME_SOCKS:
            text = str(host_text).strip()
            if " " in text:
                prefix, _, rest = text.partition(" ")
                prefix_low = prefix.casefold()
                raw_host = rest.strip()
                if prefix_low in {"5", "5h"}:
                    schemes = ("socks5h",)
                elif prefix_low == "4a":
                    schemes = ("socks4a",)
                elif prefix_low == "4":
                    schemes = ("socks4a", "socks4")
                else:
                    continue
            else:
                raw_host = text
                schemes = ("socks5h", "socks4a")
            default_port = 1080
        else:
            continue

        formatted_host = _format_pac_host(raw_host)
        if not formatted_host:
            continue
        effective_port = int(port) if port else default_port
        if not 1 <= effective_port <= 65535:
            continue

        for proto in schemes:
            candidate = f"{proto}://{formatted_host}:{effective_port}"
            try:
                parsed = urlsplit(candidate)
                parsed_port = parsed.port
            except ValueError:
                continue
            if not parsed.hostname or not parsed_port:
                continue
            if candidate not in seen:
                seen.add(candidate)
                proxies.append(candidate)

    return tuple(proxies), False


def resolve_windows_pac(target_url, *, auto_config_url=None, auto_detect=False, timeout=2.0):
    """Evaluate a Windows http(s) PAC script or WPAD setting for target_url."""
    if os.name != "nt" or (not auto_config_url and not auto_detect):
        return PacResolution((), False, False)
    if auto_config_url:
        try:
            scheme = urlsplit(auto_config_url).scheme.casefold()
        except ValueError:
            return PacResolution((), False, False)
        if scheme not in {"http", "https"}:
            return PacResolution((), False, False)

    try:
        winhttp, _kernel32 = _bind_winhttp()
    except (OSError, AttributeError):
        return PacResolution((), False, False)

    session = winhttp.WinHttpOpen("StreamChatRecorder", _WINHTTP_ACCESS_TYPE_NO_PROXY, None, None, _WINHTTP_FLAG_ASYNC)
    if not session:
        return PacResolution((), False, False)

    done = threading.Event()
    resolver_closed = threading.Event()
    session_closed = threading.Event()
    resolver = ctypes.c_void_p()
    failed = False
    session_val = int(session)

    @_STATUS_CALLBACK_TYPE
    def _on_status(handle, _context, status, _info, _info_len):
        nonlocal failed
        handle_val = int(handle or 0)
        if status == _WINHTTP_CALLBACK_STATUS_GETPROXYFORURL_COMPLETE:
            done.set()
        elif status == _WINHTTP_CALLBACK_STATUS_REQUEST_ERROR:
            failed = True
            done.set()
        elif status == _WINHTTP_CALLBACK_STATUS_HANDLE_CLOSING:
            if resolver.value and handle_val == int(resolver.value):
                resolver_closed.set()
            elif handle_val == session_val:
                session_closed.set()

    try:
        timeout_ms = max(250, min(5000, int(float(timeout) * 1000)))
        winhttp.WinHttpSetTimeouts(session, timeout_ms, timeout_ms, timeout_ms, timeout_ms)
        if int(winhttp.WinHttpSetStatusCallback(
            session, _on_status, _WINHTTP_CALLBACK_FLAG_ALL_NOTIFICATIONS, 0
        ) or 0) == (-1 & ((1 << (8 * ctypes.sizeof(ctypes.c_void_p))) - 1)):
            return PacResolution((), False, False)

        if winhttp.WinHttpCreateProxyResolver(session, ctypes.byref(resolver)) != 0 or not resolver.value:
            return PacResolution((), False, False)

        if auto_config_url:
            opts = _WINHTTP_AUTOPROXY_OPTIONS(
                dwFlags=_WINHTTP_AUTOPROXY_CONFIG_URL,
                dwAutoDetectFlags=0,
                lpszAutoConfigUrl=auto_config_url,
                fAutoLogonIfChallenged=False,
            )
        else:
            opts = _WINHTTP_AUTOPROXY_OPTIONS(
                dwFlags=_WINHTTP_AUTOPROXY_AUTO_DETECT,
                dwAutoDetectFlags=_WINHTTP_AUTO_DETECT_TYPE_DHCP | _WINHTTP_AUTO_DETECT_TYPE_DNS_A,
                lpszAutoConfigUrl=None,
                fAutoLogonIfChallenged=False,
            )

        rc = winhttp.WinHttpGetProxyForUrlEx(resolver, target_url, ctypes.byref(opts), 0)
        if rc == _ERROR_IO_PENDING:
            if not done.wait(max(0.25, float(timeout))):
                return PacResolution((), False, False)
        elif rc != 0:
            return PacResolution((), False, False)

        if failed:
            return PacResolution((), False, False)

        result = _WINHTTP_PROXY_RESULT()
        if winhttp.WinHttpGetProxyResult(resolver, ctypes.byref(result)) != 0:
            return PacResolution((), False, False)
        try:
            raw_entries = [
                (
                    bool(result.pEntries[i].fProxy),
                    bool(result.pEntries[i].fBypass),
                    int(result.pEntries[i].ProxyScheme),
                    result.pEntries[i].pwszProxy,
                    int(result.pEntries[i].ProxyPort),
                )
                for i in range(result.cEntries)
            ]
        finally:
            winhttp.WinHttpFreeProxyResult(ctypes.byref(result))

        proxies, direct = parse_winhttp_proxy_entries(raw_entries)
        return PacResolution(proxies=proxies, direct=direct, resolved=True)
    except OSError:
        return PacResolution((), False, False)
    finally:
        if resolver.value:
            winhttp.WinHttpCloseHandle(resolver)
            resolver_closed.wait(0.5)
        winhttp.WinHttpCloseHandle(session)
        if not session_closed.wait(0.5):
            # Keep the ctypes callback alive if Windows fires a late close notification.
            with _CALLBACK_LOCK:
                _RETAINED_CALLBACKS.append(_on_status)
