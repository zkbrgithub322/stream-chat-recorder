"""Select and preserve the HTTP proxy or system route for a live recording."""

from lib.i18n import tr

import os
import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from urllib import request
from urllib.parse import urlsplit

if __package__:
    from . import socks_bridge, windows_pac
    from .windows_proxy_clients import known_proxy_listeners
else:
    import socks_bridge
    import windows_pac
    from windows_proxy_clients import known_proxy_listeners


PROXY_ENV_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                  "http_proxy", "https_proxy", "all_proxy")
TWITCH_ROUTE_HOSTS = ("www.twitch.tv", "gql.twitch.tv", "irc-ws.chat.twitch.tv")
TWITCH_PROBE_URL = "https://gql.twitch.tv/gql"


@dataclass(frozen=True)
class RecordingRoute:
    proxy_url: str | None
    source: str
    client: str = ""


def http_proxy_url(value):
    if not value or any(character.isspace() for character in value):
        return None
    if "://" not in value:
        value = "http://" + value
    try:
        url = urlsplit(value)
        if url.scheme in {"http", "https"} and url.hostname and url.port != 0 and not (
                url.query or url.fragment or url.path not in ("", "/")):
            return value
    except ValueError:
        pass
    return None


def proxy_endpoint(proxy_url):
    if not proxy_url:
        return None
    try:
        url = urlsplit(proxy_url)
        return (url.hostname, url.port or {"http": 80, "https": 443}.get(url.scheme, 1080)) if url.hostname else None
    except ValueError:
        return None


def command_proxy_url(command):
    """Return the last explicit yt-dlp proxy option, including an empty value."""
    proxy = None
    for index, argument in enumerate(command):
        if argument.startswith("--proxy="):
            proxy = argument.split("=", 1)[1]
        elif argument == "--proxy" and index + 1 < len(command):
            proxy = command[index + 1]
    return proxy


def socks_proxy_url(value):
    return socks_bridge.socks_proxy_url(value)


def supported_proxy_url(value):
    return socks_proxy_url(value) or http_proxy_url(value)


def expand_proxy_candidates(value):
    http_url = http_proxy_url(value)
    if http_url:
        return (http_url,)
    return socks_bridge.expand_socks_candidates(value)


def open_recording_proxy_bridge(proxy_url):
    if socks_proxy_url(proxy_url):
        return socks_bridge.LocalSocksBridge(proxy_url)
    return None


def route_description(route):
    if route.proxy_url:
        if socks_proxy_url(route.proxy_url):
            protocol = socks_bridge.socks_protocol_label(route.proxy_url)
            return tr('{0}-прокси {1}').format(protocol, route.client) if route.client else tr('настроенный {0}-прокси').format(protocol)
        return tr('прокси {0}').format(route.client) if route.client else tr("настроенный прокси")
    return tr("напрямую через маршрут ОС") if route.source == "direct" else tr("системный маршрут")


def recording_probe_options(direct, declared_proxy):
    proxy_url = None if direct else supported_proxy_url(declared_proxy)
    return {"direct": direct, "proxy_url": proxy_url} if proxy_url else {"direct": direct}


def _windows_bypasses_twitch():
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            if not enabled:
                return False
            exceptions, _ = winreg.QueryValueEx(key, "ProxyOverride")
    except OSError:
        return False
    # Compare hostnames without resolving them through the system DNS first.
    patterns = (part.strip().casefold().split("://")[-1].partition(":")[0]
                for part in exceptions.split(";")) if isinstance(exceptions, str) else ()
    return any(fnmatchcase(host, pattern) for pattern in patterns for host in TWITCH_ROUTE_HOSTS)


def _proxies_for_twitch():
    """Return configured candidates, whether to stop after them, and WPAD availability."""
    environment = request.getproxies_environment()
    if any(request.proxy_bypass_environment(host, environment) for host in TWITCH_ROUTE_HOSTS):
        return (), True, False
    raw_env = [environment.get(scheme) for scheme in ("https", "http", "all") if environment.get(scheme)]
    # Prefer direct HTTP/HTTPS proxy entries over ALL_PROXY/SOCKS when both are present.
    configured = [val for val in raw_env if http_proxy_url(val)] + [val for val in raw_env if not http_proxy_url(val)]
    try_wpad = False
    if os.name == "nt":
        ie_config = windows_pac.get_windows_ie_proxy_config()
        try_wpad = bool(ie_config and ie_config.auto_detect)
        if ie_config and ie_config.auto_config_url:
            pac = windows_pac.resolve_windows_pac(
                TWITCH_PROBE_URL, auto_config_url=ie_config.auto_config_url
            )
            if pac.resolved:
                configured.extend(pac.proxies)
                if pac.direct:
                    return tuple(configured), True, False

        if _windows_bypasses_twitch():
            return tuple(configured), True, False

        system = request.getproxies_registry()
        system_socks = system.get("socks")
        for scheme in ("https", "http"):
            value = system.get(scheme)
            if not value:
                continue
            # stdlib getproxies_registry mirrors socks= as socks4:// into http/https; keep HTTP priority
            # and preserve generic socks= so socks5h:// is probed before socks4a://.
            if http_proxy_url(value) or not system_socks:
                configured.append(value)
        if system_socks:
            configured.append(system_socks)
        for scheme in ("socks5h", "socks5", "socks4a", "socks4"):
            value = system.get(scheme)
            if value:
                configured.append(value if "://" in value else f"{scheme}://{value}")

    return tuple(configured), False, try_wpad


def _reaches_twitch(proxy_url):
    """Verify HTTP CONNECT or SOCKS tunnel and Twitch TLS; an open local port isn't enough."""
    if socks_proxy_url(proxy_url):
        return socks_bridge.probe_https_over_socks(
            proxy_url, host="gql.twitch.tv", port=443, path="/gql",
            connect_timeout=0.6, read_timeout=1.25,
        )

    import requests

    try:
        with requests.Session() as session:
            session.trust_env = False
            session.proxies = {"https": proxy_url}
            with session.get(TWITCH_PROBE_URL, timeout=(0.6, 1.25),
                             allow_redirects=False, stream=True) as response:
                return response.status_code in {200, 400, 401, 404, 405}
    except (requests.RequestException, ValueError, OSError):
        return False


def select_recording_route(configured_proxy=None, *, direct=False):
    """Resolve a live route once, exclusively from this user's OS and clients."""
    if direct or configured_proxy == "":
        return RecordingRoute(None, "direct")
    if configured_proxy is not None:
        return RecordingRoute(supported_proxy_url(configured_proxy) or configured_proxy, "explicit")

    values, stop_after_configured, try_wpad = _proxies_for_twitch()
    if stop_after_configured and not values:
        return RecordingRoute(None, "windows")
    listeners = known_proxy_listeners()
    owners = {(listener.host, listener.port): listener.client for listener in listeners}

    def owner_for(url):
        endpoint = proxy_endpoint(url)
        if not endpoint:
            return ""
        host, port = endpoint
        if host == "localhost":
            names = {owners[address, port] for address in ("127.0.0.1", "::1") if (address, port) in owners}
            return next(iter(names)) if len(names) == 1 else ""
        return owners.get((host, port), "")

    tried = set()

    def verified_system_route(candidates):
        for value in candidates:
            for url in expand_proxy_candidates(value):
                if url not in tried:
                    tried.add(url)
                    if _reaches_twitch(url):
                        return RecordingRoute(url, "system", owner_for(url))
        return None

    route = verified_system_route(values)
    if route is not None:
        return route
    if stop_after_configured:
        return RecordingRoute(None, "windows")

    if try_wpad:
        pac = windows_pac.resolve_windows_pac(TWITCH_PROBE_URL, auto_detect=True)
        if pac.resolved:
            route = verified_system_route(pac.proxies)
            if route is not None:
                return route
            if pac.direct:
                return RecordingRoute(None, "windows")

    local_listeners = listeners[:6]
    # Prefer direct HTTP/mixed client ports first; probe SOCKS5-only ports second.
    for scheme in ("http", "socks5h"):
        for listener in local_listeners:
            host = f"[{listener.host}]" if ":" in listener.host else listener.host
            url = f"{scheme}://{host}:{listener.port}"
            if url not in tried and _reaches_twitch(url):
                return RecordingRoute(url, "client", listener.client)
    return RecordingRoute(None, "windows")


def redact_proxy_credentials(text):
    return re.sub(r"((?:https?|socks[45]?[ah]?)://)[^\s/'\"<>]+@",
                  r"\1***@", text, flags=re.IGNORECASE)


def direct_download_command(command):
    """yt-dlp treats an empty --proxy as explicit direct, not OS discovery."""
    return proxy_download_command(command, "")


def proxy_download_command(command, proxy_url):
    result = []
    skip_value = False
    for argument in command:
        if skip_value:
            skip_value = False
            continue
        if argument == "--proxy":
            skip_value = True
        elif not argument.startswith("--proxy="):
            result.append(argument)
    return result + ["--proxy", proxy_url]


def download_environment(direct=False, proxy_url=None):
    """Return a child-only environment, preserving the parent's configuration."""
    environment = os.environ.copy()
    if direct or proxy_url:
        for key in PROXY_ENV_KEYS:
            environment.pop(key, None)
    if not direct and proxy_url:
        keys = PROXY_ENV_KEYS[:3] if os.name == "nt" else PROXY_ENV_KEYS
        environment.update(dict.fromkeys(keys, proxy_url))
    return environment
