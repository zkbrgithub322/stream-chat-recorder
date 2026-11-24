"""Pure-stdlib SOCKS4/4a/5/5h client, TLS prober, and local HTTP-to-SOCKS bridge."""

import base64
from dataclasses import dataclass
import hmac
import ipaddress
import secrets
import socket
import ssl
import struct
import threading
from urllib.parse import unquote, urlsplit


SOCKS_SCHEMES = frozenset({"socks", "socks4", "socks4a", "socks5", "socks5h"})
_HTTP_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"})
_HOP_BY_HOP_HEADERS = frozenset({
    "proxy-authorization", "proxy-connection", "connection",
    "keep-alive", "te", "trailers", "upgrade",
})
_MAX_HEADER_BYTES = 65536
_RELAY_CHUNK_BYTES = 65536


@dataclass(frozen=True)
class ParsedSocksUrl:
    scheme: str
    host: str
    port: int
    username: str | None = None
    password: str | None = None


def parse_socks_url(value):
    """Parse and validate a SOCKS proxy URL, rejecting malformed or relative inputs."""
    if not isinstance(value, str) or not value or any(ch.isspace() for ch in value):
        return None
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        return None
    if url.scheme not in SOCKS_SCHEMES or not url.hostname or port == 0:
        return None
    if url.query or url.fragment or url.path not in ("", "/"):
        return None
    username = unquote(url.username) if url.username is not None else None
    password = (unquote(url.password) if url.password is not None else "") if username is not None else None
    return ParsedSocksUrl(
        scheme=url.scheme,
        host=url.hostname,
        port=port if port is not None else 1080,
        username=username,
        password=password,
    )


def socks_proxy_url(value):
    """Return value if it is a valid SOCKS proxy URL, otherwise None."""
    return value if parse_socks_url(value) is not None else None


def socks_protocol_label(value):
    """Return a concise protocol label for user-facing route logs."""
    parsed = parse_socks_url(value)
    if parsed is None:
        return ""
    if parsed.scheme in {"socks5", "socks5h", "socks"}:
        return "SOCKS5"
    return "SOCKS4"


def expand_socks_candidates(value):
    """Expand generic 'socks://' into SOCKS5h first and SOCKS4a second."""
    parsed = parse_socks_url(value)
    if parsed is None:
        return ()
    if parsed.scheme != "socks":
        return (value,)
    parts = urlsplit(value)
    return (
        parts._replace(scheme="socks5h").geturl(),
        parts._replace(scheme="socks4a").geturl(),
    )


def _recv_exact(sock, size):
    chunks = bytearray()
    while len(chunks) < size:
        chunk = sock.recv(size - len(chunks))
        if not chunk:
            raise OSError("Unexpected EOF during SOCKS handshake")
        chunks.extend(chunk)
    return bytes(chunks)


def open_socks_tunnel(proxy_url, target_host, target_port, timeout=5.0):
    """Open a TCP connection to target_host:target_port through a SOCKS4/4a/5/5h proxy."""
    parsed = parse_socks_url(proxy_url)
    if parsed is None:
        raise ValueError("Invalid SOCKS proxy URL")
    port = int(target_port)
    if not 1 <= port <= 65535:
        raise ValueError(f"Invalid target port: {target_port}")
    clean_host = (target_host or "").strip().strip("[]")
    if not clean_host or any(ch.isspace() for ch in clean_host):
        raise ValueError("Invalid target host")

    sock = socket.create_connection((parsed.host, parsed.port), timeout=timeout)
    try:
        sock.settimeout(timeout)
        if parsed.scheme in {"socks5", "socks5h"}:
            _handshake_socks5(sock, parsed, clean_host, port)
        else:
            _handshake_socks4(sock, parsed, clean_host, port)
        return sock
    except Exception:
        sock.close()
        raise


def _handshake_socks5(sock, parsed, target_host, target_port):
    greeting = b"\x05\x02\x00\x02" if parsed.username is not None else b"\x05\x01\x00"
    sock.sendall(greeting)
    ver, method = _recv_exact(sock, 2)
    if ver != 0x05:
        raise OSError(f"Unexpected SOCKS5 version: {ver}")
    if method == 0x02:
        if parsed.username is None:
            raise OSError("SOCKS5 proxy requires credentials")
        user_bytes = parsed.username.encode("utf-8")
        pass_bytes = (parsed.password or "").encode("utf-8")
        if len(user_bytes) > 255 or len(pass_bytes) > 255:
            raise ValueError("SOCKS5 credentials exceed 255 bytes")
        sock.sendall(bytes([0x01, len(user_bytes)]) + user_bytes + bytes([len(pass_bytes)]) + pass_bytes)
        auth_ver, status = _recv_exact(sock, 2)
        if auth_ver != 0x01 or status != 0x00:
            raise OSError(f"SOCKS5 authentication failed with status {status}")
    elif method != 0x00:
        raise OSError(f"Unsupported SOCKS5 auth method: {method}")

    try:
        ip = ipaddress.ip_address(target_host)
    except ValueError:
        host_bytes = target_host.encode("idna")
        if not 1 <= len(host_bytes) <= 255:
            raise ValueError("Target hostname length invalid for SOCKS5")
        addr_payload = bytes([0x03, len(host_bytes)]) + host_bytes
    else:
        atyp = 0x01 if ip.version == 4 else 0x04
        addr_payload = bytes([atyp]) + ip.packed

    sock.sendall(b"\x05\x01\x00" + addr_payload + struct.pack("!H", target_port))
    ver, rep, _rsv, atyp = _recv_exact(sock, 4)
    if ver != 0x05 or rep != 0x00:
        raise OSError(f"SOCKS5 CONNECT rejected with reply code {rep}")
    if atyp == 0x01:
        _recv_exact(sock, 6)
    elif atyp == 0x04:
        _recv_exact(sock, 18)
    elif atyp == 0x03:
        domain_len = _recv_exact(sock, 1)[0]
        _recv_exact(sock, domain_len + 2)
    else:
        raise OSError(f"Unknown SOCKS5 reply ATYP: {atyp}")


def _handshake_socks4(sock, parsed, target_host, target_port):
    user_bytes = (parsed.username or "").encode("utf-8") + b"\x00"
    extra = b""
    try:
        ip = ipaddress.ip_address(target_host)
    except ValueError:
        ip_bytes = None
        if parsed.scheme == "socks4":
            try:
                infos = socket.getaddrinfo(target_host, None, socket.AF_INET)
                if infos:
                    ip_bytes = ipaddress.IPv4Address(infos[0][4][0]).packed
            except OSError:
                ip_bytes = None
        if ip_bytes is None:
            # Fall back to SOCKS4a domain resolution at the proxy.
            ip_bytes = b"\x00\x00\x00\x01"
            extra = target_host.encode("idna") + b"\x00"
    else:
        if ip.version != 4:
            raise ValueError("SOCKS4 does not support IPv6 target addresses")
        ip_bytes = ip.packed

    sock.sendall(b"\x04\x01" + struct.pack("!H", target_port) + ip_bytes + user_bytes + extra)
    reply = _recv_exact(sock, 8)
    if reply[0] != 0x00 or reply[1] != 0x5A:
        raise OSError(f"SOCKS4 CONNECT rejected with status {reply[1]}")


def probe_https_over_socks(
    proxy_url,
    host="gql.twitch.tv",
    port=443,
    path="/gql",
    *,
    connect_timeout=0.6,
    read_timeout=1.25,
    allowed_statuses=frozenset({200, 400, 401, 404, 405}),
    ssl_context=None,
):
    """Verify SOCKS tunnel + TLS handshake + HTTPS status against target host."""
    raw_sock = None
    tls_sock = None
    try:
        raw_sock = open_socks_tunnel(proxy_url, host, port, timeout=connect_timeout)
        ctx = ssl_context or ssl.create_default_context()
        tls_sock = ctx.wrap_socket(raw_sock, server_hostname=host)
        raw_sock = None
        tls_sock.settimeout(read_timeout)
        request_bytes = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}\r\n"
            "User-Agent: StreamChatRecorder\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        tls_sock.sendall(request_bytes)
        buf = bytearray()
        while b"\r\n" not in buf and len(buf) < 4096:
            chunk = tls_sock.recv(1024)
            if not chunk:
                break
            buf.extend(chunk)
        status_line = bytes(buf).split(b"\r\n", 1)[0].decode("latin-1")
        parts = status_line.split(" ", 2)
        if len(parts) < 2 or not parts[0].startswith("HTTP/"):
            return False
        return int(parts[1]) in allowed_statuses
    except (OSError, ssl.SSLError, ValueError):
        return False
    finally:
        for sock in (tls_sock, raw_sock):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass


def _read_http_head(sock):
    buf = bytearray()
    while True:
        marker = buf.find(b"\r\n\r\n")
        if marker != -1:
            return bytes(buf[:marker]), bytes(buf[marker + 4:])
        if len(buf) >= _MAX_HEADER_BYTES:
            raise ValueError("HTTP proxy request headers too large")
        chunk = sock.recv(4096)
        if not chunk:
            raise EOFError("Client closed connection before headers completed")
        buf.extend(chunk)


def _parse_connect_authority(target):
    if target.startswith("["):
        end = target.find("]:")
        if end == -1:
            return None, None
        host = target[1:end]
        port_text = target[end + 2:]
    else:
        host, sep, port_text = target.rpartition(":")
        if not sep:
            return None, None
    if not host or not port_text.isdigit():
        return None, None
    port = int(port_text)
    if not 1 <= port <= 65535:
        return None, None
    return host, port


def _pump_socket(src, dst, *, shutdown_write=True):
    try:
        while True:
            data = src.recv(_RELAY_CHUNK_BYTES)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        if shutdown_write:
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass


class LocalSocksBridge:
    """Loopback-only HTTP CONNECT / GET proxy backed by an upstream SOCKS4/5 tunnel."""

    def __init__(self, upstream_url, *, connect_timeout=15.0):
        if parse_socks_url(upstream_url) is None:
            raise ValueError(f"Unsupported SOCKS upstream URL: {upstream_url}")
        self.upstream_url = upstream_url
        self.connect_timeout = float(connect_timeout)
        self._username = "vr"
        self._password = secrets.token_urlsafe(18)
        token = base64.b64encode(f"{self._username}:{self._password}".encode("ascii")).decode("ascii")
        self._expected_auth = f"Basic {token}"

        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._active_sockets = set()
        self._threads = set()

        self._server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self._server_sock.bind(("127.0.0.1", 0))
            self._server_sock.listen(64)
            self._server_sock.settimeout(0.25)
            self.host = "127.0.0.1"
            self.port = self._server_sock.getsockname()[1]
            self.proxy_url = f"http://{self._username}:{self._password}@127.0.0.1:{self.port}"
            self._accept_thread = threading.Thread(target=self._accept_loop, name="SocksBridgeAccept", daemon=True)
            self._accept_thread.start()
        except Exception:
            self._server_sock.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def _track_socket(self, sock):
        with self._lock:
            if self._closed.is_set():
                return False
            self._active_sockets.add(sock)
            return True

    def _untrack_and_close(self, *sockets):
        with self._lock:
            for sock in sockets:
                if sock is not None:
                    self._active_sockets.discard(sock)
        for sock in sockets:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    def _accept_loop(self):
        while not self._closed.is_set():
            try:
                client_sock, _addr = self._server_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if not self._track_socket(client_sock):
                try:
                    client_sock.close()
                except OSError:
                    pass
                break
            worker = threading.Thread(
                target=self._handle_client_wrapper,
                args=(client_sock,),
                name="SocksBridgeClient",
                daemon=True,
            )
            with self._lock:
                self._threads.add(worker)
            worker.start()

    def _handle_client_wrapper(self, client_sock):
        try:
            self._handle_client(client_sock)
        finally:
            self._untrack_and_close(client_sock)
            with self._lock:
                self._threads.discard(threading.current_thread())

    @staticmethod
    def _send_error(sock, status_line, extra_headers=""):
        payload = f"{status_line}\r\n{extra_headers}Content-Length: 0\r\nConnection: close\r\n\r\n".encode("ascii")
        try:
            sock.sendall(payload)
        except OSError:
            pass

    def _handle_client(self, client_sock):
        upstream_sock = None
        try:
            client_sock.settimeout(10.0)
            head_bytes, remainder = _read_http_head(client_sock)
            lines = head_bytes.decode("latin-1").split("\r\n")
            if not lines:
                self._send_error(client_sock, "HTTP/1.1 400 Bad Request")
                return
            parts = lines[0].split(" ")
            if len(parts) != 3:
                self._send_error(client_sock, "HTTP/1.1 400 Bad Request")
                return
            method, target, version = parts
            method_upper = method.upper()

            header_pairs = []
            headers_lower = {}
            for line in lines[1:]:
                if ":" not in line:
                    continue
                name, value = line.split(":", 1)
                header_pairs.append((name.strip(), value.lstrip()))
                headers_lower[name.strip().casefold()] = value.strip()

            auth_header = headers_lower.get("proxy-authorization", "")
            if not hmac.compare_digest(auth_header, self._expected_auth):
                self._send_error(
                    client_sock,
                    "HTTP/1.1 407 Proxy Authentication Required",
                    'Proxy-Authenticate: Basic realm="StreamChatRecorder"\r\n',
                )
                return

            if method_upper == "CONNECT":
                host, port = _parse_connect_authority(target)
                if not host:
                    self._send_error(client_sock, "HTTP/1.1 400 Bad Request")
                    return
                try:
                    upstream_sock = open_socks_tunnel(self.upstream_url, host, port, timeout=self.connect_timeout)
                except (OSError, ValueError):
                    self._send_error(client_sock, "HTTP/1.1 502 Bad Gateway")
                    return
                if not self._track_socket(upstream_sock):
                    return
                client_sock.settimeout(None)
                upstream_sock.settimeout(None)
                client_sock.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                if remainder:
                    upstream_sock.sendall(remainder)
                forward = threading.Thread(
                    target=_pump_socket,
                    args=(client_sock, upstream_sock),
                    name="SocksBridgeRelay",
                    daemon=True,
                )
                forward.start()
                try:
                    _pump_socket(upstream_sock, client_sock)
                finally:
                    self._untrack_and_close(client_sock, upstream_sock)
                    upstream_sock = None
                    forward.join(timeout=1.0)
                return

            if method_upper not in _HTTP_METHODS:
                self._send_error(client_sock, "HTTP/1.1 405 Method Not Allowed")
                return

            url = urlsplit(target)
            if url.scheme.casefold() != "http" or not url.hostname:
                self._send_error(client_sock, "HTTP/1.1 400 Bad Request")
                return
            try:
                port = url.port or 80
            except ValueError:
                self._send_error(client_sock, "HTTP/1.1 400 Bad Request")
                return

            origin_path = (url.path or "/") + (f"?{url.query}" if url.query else "")
            rewritten = [f"{method_upper} {origin_path} {version}"]
            has_host = False
            for name, value in header_pairs:
                low = name.casefold()
                if low in _HOP_BY_HOP_HEADERS:
                    continue
                if low == "host":
                    has_host = True
                rewritten.append(f"{name}: {value}")
            if not has_host:
                rewritten.append(f"Host: {url.netloc}")
            rewritten.append("Connection: close")
            head_out = ("\r\n".join(rewritten) + "\r\n\r\n").encode("latin-1")

            content_length = 0
            if "content-length" in headers_lower:
                try:
                    content_length = max(0, int(headers_lower["content-length"]))
                except ValueError:
                    self._send_error(client_sock, "HTTP/1.1 400 Bad Request")
                    return

            try:
                upstream_sock = open_socks_tunnel(self.upstream_url, url.hostname, port, timeout=self.connect_timeout)
            except (OSError, ValueError):
                self._send_error(client_sock, "HTTP/1.1 502 Bad Gateway")
                return
            if not self._track_socket(upstream_sock):
                return

            client_sock.settimeout(None)
            upstream_sock.settimeout(None)
            upstream_sock.sendall(head_out)
            if remainder:
                to_send = remainder[:content_length] if content_length else b""
                if to_send:
                    upstream_sock.sendall(to_send)
                remaining = max(0, content_length - len(to_send))
            else:
                remaining = content_length
            while remaining > 0:
                chunk = client_sock.recv(min(_RELAY_CHUNK_BYTES, remaining))
                if not chunk:
                    break
                upstream_sock.sendall(chunk)
                remaining -= len(chunk)
            _pump_socket(upstream_sock, client_sock, shutdown_write=False)
        except (OSError, ValueError, EOFError, UnicodeDecodeError):
            pass
        finally:
            self._untrack_and_close(upstream_sock)

    def close(self):
        """Stop accepting connections and tear down active relay sockets cleanly."""
        if self._closed.is_set():
            return
        self._closed.set()
        try:
            self._server_sock.close()
        except OSError:
            pass
        with self._lock:
            sockets = list(self._active_sockets)
            self._active_sockets.clear()
            threads = list(self._threads)
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if self._accept_thread.is_alive() and self._accept_thread is not threading.current_thread():
            self._accept_thread.join(timeout=1.0)
        for thread in threads:
            if thread.is_alive() and thread is not threading.current_thread():
                thread.join(timeout=1.0)
