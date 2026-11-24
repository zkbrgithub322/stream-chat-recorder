"""Tests for SOCKS4/5 bridging, Windows WinHTTP PAC resolution, and auto-route selection."""

import asyncio
import contextlib
import http.server
import io
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import urllib.request

import aiohttp
import requests

from lib import chat_recorder
from lib import connection_policy as policy
from lib import socks_bridge
from lib import windows_pac
import stream_chat_recorder as recording


def _recv_exact(sock, size):
    buf = bytearray()
    while len(buf) < size:
        chunk = sock.recv(size - len(buf))
        if not chunk:
            raise EOFError("unexpected EOF")
        buf.extend(chunk)
    return bytes(buf)


def _relay_pair(left, right, active_sockets, lock):
    def pump(src, dst):
        try:
            while True:
                data = src.recv(32768)
                if not data:
                    break
                dst.sendall(data)
        except OSError:
            pass
        finally:
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    t = threading.Thread(target=pump, args=(left, right), daemon=True)
    t.start()
    try:
        pump(right, left)
    finally:
        t.join(timeout=1.0)
        with lock:
            active_sockets.discard(left)
            active_sockets.discard(right)
        for sock in (left, right):
            try:
                sock.close()
            except OSError:
                pass


class MockSocks5Server:
    """In-process SOCKS5 server forwarding local targets and tracking requested hosts."""

    def __init__(self, *, expected_auth=None, connect_map=None, reject_code=0x00):
        self.expected_auth = expected_auth
        self.connect_map = dict(connect_map or {})
        self.reject_code = reject_code
        self.targets = []
        self.auth_seen = []
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._sockets = set()
        self._threads = set()
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(32)
        self._srv.settimeout(0.2)
        self.port = self._srv.getsockname()[1]
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._accept_thread.start()

    def url(self, *, auth=None, scheme="socks5h"):
        if auth is not None:
            return f"{scheme}://{auth[0]}:{auth[1]}@127.0.0.1:{self.port}"
        return f"{scheme}://127.0.0.1:{self.port}"

    def _accept_loop(self):
        while not self._closed.is_set():
            try:
                client, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._lock:
                if self._closed.is_set():
                    client.close()
                    break
                self._sockets.add(client)
            t = threading.Thread(target=self._handle_wrap, args=(client,), daemon=True)
            with self._lock:
                self._threads.add(t)
            t.start()

    def _handle_wrap(self, client):
        try:
            self._handle(client)
        except (OSError, EOFError):
            pass
        finally:
            with self._lock:
                self._sockets.discard(client)
                self._threads.discard(threading.current_thread())
            try:
                client.close()
            except OSError:
                pass

    def _handle(self, client):
        client.settimeout(5.0)
        ver, nmethods = _recv_exact(client, 2)
        methods = _recv_exact(client, nmethods)
        if ver != 0x05:
            return
        if self.expected_auth is not None:
            if 0x02 not in methods:
                client.sendall(b"\x05\xff")
                return
            client.sendall(b"\x05\x02")
            auth_ver = _recv_exact(client, 1)[0]
            ulen = _recv_exact(client, 1)[0]
            user = _recv_exact(client, ulen).decode("utf-8")
            plen = _recv_exact(client, 1)[0]
            password = _recv_exact(client, plen).decode("utf-8")
            with self._lock:
                self.auth_seen.append((user, password))
            if auth_ver != 0x01 or (user, password) != self.expected_auth:
                client.sendall(b"\x01\x01")
                return
            client.sendall(b"\x01\x00")
        else:
            client.sendall(b"\x05\x00")

        ver, cmd, _rsv, atyp = _recv_exact(client, 4)
        if ver != 0x05 or cmd != 0x01:
            return
        if atyp == 0x01:
            host = socket.inet_ntop(socket.AF_INET, _recv_exact(client, 4))
        elif atyp == 0x04:
            host = socket.inet_ntop(socket.AF_INET6, _recv_exact(client, 16))
        elif atyp == 0x03:
            dlen = _recv_exact(client, 1)[0]
            host = _recv_exact(client, dlen).decode("idna")
        else:
            return
        port = struct.unpack("!H", _recv_exact(client, 2))[0]
        with self._lock:
            self.targets.append((host, port))

        if self.reject_code != 0x00:
            client.sendall(bytes([0x05, self.reject_code, 0x00, 0x01]) + b"\x00" * 6)
            return

        dest_host, dest_port = self.connect_map.get((host, port), (host, port))
        if (host, port) not in self.connect_map and host not in ("127.0.0.1", "localhost", "::1"):
            client.sendall(b"\x05\x05\x00\x01" + b"\x00" * 6)
            return

        upstream = socket.create_connection((dest_host, dest_port), timeout=5.0)
        with self._lock:
            if self._closed.is_set():
                upstream.close()
                return
            self._sockets.add(upstream)
        client.settimeout(None)
        upstream.settimeout(None)
        client.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
        _relay_pair(client, upstream, self._sockets, self._lock)

    def close(self):
        if self._closed.is_set():
            return
        self._closed.set()
        try:
            self._srv.close()
        except OSError:
            pass
        with self._lock:
            socks = list(self._sockets)
            self._sockets.clear()
            threads = list(self._threads)
        for sock in socks:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if self._accept_thread.is_alive():
            self._accept_thread.join(timeout=1.0)
        for t in threads:
            if t.is_alive():
                t.join(timeout=1.0)


class MockSocks4Server:
    """In-process SOCKS4/4a server forwarding to 127.0.0.1 or connect_map."""

    def __init__(self, *, connect_map=None):
        self.connect_map = dict(connect_map or {})
        self.targets = []
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._sockets = set()
        self._threads = set()
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(16)
        self._srv.settimeout(0.2)
        self.port = self._srv.getsockname()[1]
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._accept_thread.start()

    def _accept_loop(self):
        while not self._closed.is_set():
            try:
                client, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._lock:
                if self._closed.is_set():
                    client.close()
                    break
                self._sockets.add(client)
            t = threading.Thread(target=self._handle_wrap, args=(client,), daemon=True)
            with self._lock:
                self._threads.add(t)
            t.start()

    @staticmethod
    def _read_cstr(sock):
        buf = bytearray()
        while True:
            ch = _recv_exact(sock, 1)
            if ch == b"\x00":
                return bytes(buf).decode("utf-8", errors="replace")
            buf.extend(ch)

    def _handle_wrap(self, client):
        try:
            client.settimeout(5.0)
            vn, cd, port_hi, port_lo, *ip_raw = _recv_exact(client, 8)
            ip_bytes = bytes(ip_raw)
            port = (port_hi << 8) | port_lo
            _userid = self._read_cstr(client)
            if vn != 0x04 or cd != 0x01:
                return
            if ip_bytes[:3] == b"\x00\x00\x00" and ip_bytes[3] != 0:
                host = self._read_cstr(client)
            else:
                host = socket.inet_ntop(socket.AF_INET, ip_bytes)
            with self._lock:
                self.targets.append((host, port))
            dest_host, dest_port = self.connect_map.get((host, port), (host, port))
            upstream = socket.create_connection((dest_host, dest_port), timeout=5.0)
            with self._lock:
                self._sockets.add(upstream)
            client.settimeout(None)
            upstream.settimeout(None)
            client.sendall(b"\x00\x5A\x00\x00\x00\x00\x00\x00")
            _relay_pair(client, upstream, self._sockets, self._lock)
        except (OSError, EOFError):
            pass
        finally:
            with self._lock:
                self._sockets.discard(client)
                self._threads.discard(threading.current_thread())
            try:
                client.close()
            except OSError:
                pass

    def close(self):
        if self._closed.is_set():
            return
        self._closed.set()
        try:
            self._srv.close()
        except OSError:
            pass
        with self._lock:
            socks = list(self._sockets)
            self._sockets.clear()
            threads = list(self._threads)
        for sock in socks:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if self._accept_thread.is_alive():
            self._accept_thread.join(timeout=1.0)
        for t in threads:
            if t.is_alive():
                t.join(timeout=1.0)


def _start_echo_server():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    srv.settimeout(0.2)
    stop = threading.Event()
    port = srv.getsockname()[1]

    def run():
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                while True:
                    data = conn.recv(4096)
                    if not data:
                        break
                    conn.sendall(data)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    def cleanup():
        stop.set()
        srv.close()
        thread.join(timeout=1.0)

    return port, cleanup


class SocksBridgeTests(unittest.TestCase):
    def test_parse_and_expand_socks_urls(self):
        parsed = socks_bridge.parse_socks_url("socks5h://user%401:p%40ss@[::1]:1081")
        self.assertEqual(parsed, socks_bridge.ParsedSocksUrl("socks5h", "::1", 1081, "user@1", "p@ss"))
        self.assertEqual(socks_bridge.parse_socks_url("socks://127.0.0.1").port, 1080)
        self.assertEqual(
            socks_bridge.expand_socks_candidates("socks://u:p@127.0.0.1:1080"),
            ("socks5h://u:p@127.0.0.1:1080", "socks4a://u:p@127.0.0.1:1080"),
        )
        self.assertEqual(socks_bridge.socks_protocol_label("socks5://127.0.0.1:1080"), "SOCKS5")
        self.assertEqual(socks_bridge.socks_protocol_label("socks4a://127.0.0.1:1080"), "SOCKS4")
        for invalid in (
            "", None, "http://127.0.0.1:8080", "socks5://127.0.0.1:0",
            "socks5://127.0.0.1:1080/path", "socks5://127.0.0.1:1080?x=1", "socks5://bad host:1080",
        ):
            with self.subTest(invalid=invalid):
                self.assertIsNone(socks_bridge.parse_socks_url(invalid))
                self.assertEqual(socks_bridge.expand_socks_candidates(invalid), ())

    def test_socks5_tunnel_no_auth_and_rfc1929_auth(self):
        echo_port, stop_echo = _start_echo_server()
        socks_srv = MockSocks5Server(expected_auth=("alice", "s3cr3t"))
        try:
            with socks_bridge.open_socks_tunnel(socks_srv.url(auth=("alice", "s3cr3t")), "127.0.0.1", echo_port) as sock:
                sock.sendall(b"ping-socks5")
                sock.shutdown(socket.SHUT_WR)
                self.assertEqual(_recv_exact(sock, 11), b"ping-socks5")
            self.assertEqual(socks_srv.auth_seen, [("alice", "s3cr3t")])
            with self.assertRaises(OSError):
                socks_bridge.open_socks_tunnel(socks_srv.url(auth=("alice", "wrong")), "127.0.0.1", echo_port)
        finally:
            socks_srv.close()
            stop_echo()

        rejected = MockSocks5Server(reject_code=0x05)
        try:
            with self.assertRaises(OSError):
                socks_bridge.open_socks_tunnel(rejected.url(), "127.0.0.1", 80)
        finally:
            rejected.close()

    def test_socks4_and_socks4a_tunnel(self):
        echo_port, stop_echo = _start_echo_server()
        socks4 = MockSocks4Server(connect_map={("echo.test", echo_port): ("127.0.0.1", echo_port)})
        try:
            with socks_bridge.open_socks_tunnel(f"socks4://127.0.0.1:{socks4.port}", "127.0.0.1", echo_port) as sock:
                sock.sendall(b"s4-ip")
                sock.shutdown(socket.SHUT_WR)
                self.assertEqual(_recv_exact(sock, 5), b"s4-ip")
            with socks_bridge.open_socks_tunnel(f"socks4a://127.0.0.1:{socks4.port}", "echo.test", echo_port) as sock:
                sock.sendall(b"s4a-host")
                sock.shutdown(socket.SHUT_WR)
                self.assertEqual(_recv_exact(sock, 8), b"s4a-host")
            self.assertEqual(socks4.targets, [("127.0.0.1", echo_port), ("echo.test", echo_port)])
        finally:
            socks4.close()
            stop_echo()

    def test_probe_https_over_socks_parses_statuses_and_closes_sockets(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        srv.settimeout(0.2)
        stop = threading.Event()
        responses = [b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n",
                     b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n"]

        def serve():
            while not stop.is_set():
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                with conn:
                    conn.recv(1024)
                    conn.sendall(responses.pop(0))

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        socks_srv = MockSocks5Server(connect_map={("gql.twitch.tv", 443): ("127.0.0.1", srv.getsockname()[1])})
        passthrough_ctx = Mock()
        passthrough_ctx.wrap_socket.side_effect = lambda sock, **_kw: sock
        try:
            self.assertTrue(socks_bridge.probe_https_over_socks(
                socks_srv.url(), ssl_context=passthrough_ctx, connect_timeout=2.0, read_timeout=2.0
            ))
            self.assertFalse(socks_bridge.probe_https_over_socks(
                socks_srv.url(), ssl_context=passthrough_ctx, connect_timeout=2.0, read_timeout=2.0
            ))
        finally:
            stop.set()
            srv.close()
            thread.join(timeout=1.0)
            socks_srv.close()

    def test_bridge_enforces_407_and_serves_requests_urllib_aiohttp_and_ffmpeg(self):
        class TestHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/clip.ts":
                    body = ts_payload
                    ctype = "video/mp2t"
                else:
                    body = b'{"ok":true}'
                    ctype = "application/json"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        ffmpeg_bin = shutil.which("ffmpeg")
        self.assertIsNotNone(ffmpeg_bin, "ffmpeg must be available for bridge verification")
        ts_payload = subprocess.check_output([
            ffmpeg_bin, "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=black:s=64x64:d=0.25",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo:d=0.25",
            "-shortest", "-c:v", "libx264", "-preset", "ultrafast",
            "-c:a", "aac", "-f", "mpegts", "pipe:1",
        ])

        echo_port, stop_echo = _start_echo_server()
        http_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), TestHandler)
        http_port = http_srv.server_address[1]
        http_thread = threading.Thread(target=http_srv.serve_forever, daemon=True)
        http_thread.start()

        socks_srv = MockSocks5Server(connect_map={
            ("echo.invalid", 443): ("127.0.0.1", echo_port),
            ("irc-ws.chat.twitch.tv", 443): ("127.0.0.1", echo_port),
        })
        bridge = socks_bridge.LocalSocksBridge(socks_srv.url())
        try:
            # Unauthenticated clients must get 407 Proxy Authentication Required.
            with socket.create_connection(("127.0.0.1", bridge.port), timeout=3.0) as raw:
                raw.sendall(b"CONNECT echo.invalid:443 HTTP/1.1\r\nHost: echo.invalid:443\r\n\r\n")
                reply = raw.recv(4096).decode("latin-1")
                self.assertIn("407 Proxy Authentication Required", reply)
                self.assertIn("Proxy-Authenticate: Basic", reply)

            # Plain HTTP over requests + urllib.request.ProxyHandler + chat_recorder._open_url.
            r = requests.get(
                f"http://127.0.0.1:{http_port}/json",
                proxies={"http": bridge.proxy_url, "https": bridge.proxy_url},
                timeout=3.0,
            )
            self.assertEqual(r.json(), {"ok": True})

            req = urllib.request.Request(f"http://127.0.0.1:{http_port}/json")
            with chat_recorder._open_url(req, 3.0, proxy=bridge.proxy_url) as resp:
                self.assertEqual(resp.read(), b'{"ok":true}')

            # Authenticated CONNECT tunnel + aiohttp proxy handshake test.
            async def run_aiohttp():
                async with aiohttp.ClientSession(trust_env=False) as session:
                    with self.assertRaises(Exception):
                        await asyncio.wait_for(
                            session.ws_connect("wss://irc-ws.chat.twitch.tv:443", proxy=bridge.proxy_url, timeout=0.6),
                            timeout=1.5,
                        )

            asyncio.run(run_aiohttp())
            self.assertIn(("irc-ws.chat.twitch.tv", 443), socks_srv.targets)

            # Real FFmpeg reading MPEG-TS through LocalSocksBridge after 407 auth challenge.
            ff = subprocess.run(
                [ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-i",
                 f"http://127.0.0.1:{http_port}/clip.ts", "-f", "null", "-"],
                env={**os.environ, "HTTP_PROXY": bridge.proxy_url, "http_proxy": bridge.proxy_url},
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(ff.returncode, 0, ff.stderr)
        finally:
            bridge.close()
            socks_srv.close()
            http_srv.shutdown()
            http_srv.server_close()
            http_thread.join(timeout=1.0)
            stop_echo()


class WindowsPacTests(unittest.TestCase):
    def test_parse_winhttp_proxy_entries_variants_and_quirks(self):
        self.assertEqual(
            windows_pac.parse_winhttp_proxy_entries([
                (True, False, 1, "127.0.0.1", 2080),
                (True, False, 2, "127.0.0.1", 2443),
            ]),
            (("http://127.0.0.1:2080", "https://127.0.0.1:2443"), False),
        )
        self.assertEqual(
            windows_pac.parse_winhttp_proxy_entries([
                (True, False, 4, "5 127.0.0.1", 1080),
                (True, False, 4, "127.0.0.1", 1081),
                (True, False, 4, "5 [", 1080),
                (True, False, 4, "4A [::1]", 1082),
                (False, True, 0, None, 0),
                (True, False, 1, "ignored.invalid", 8080),
            ]),
            ((
                "socks5h://127.0.0.1:1080",
                "socks5h://127.0.0.1:1081",
                "socks4a://127.0.0.1:1081",
                "socks4a://[::1]:1082",
            ), True),
        )
        self.assertEqual(
            windows_pac.parse_winhttp_proxy_entries([(False, True, 0, None, 0)]),
            ((), True),
        )

    @unittest.skipUnless(os.name == "nt", "WinHTTP PAC resolver requires Windows")
    def test_resolve_windows_pac_against_local_pac_http_server(self):
        cases = {
            "/http.pac": 'function FindProxyForURL(u,h){return "PROXY 127.0.0.1:2080";}',
            "/socks5.pac": 'function FindProxyForURL(u,h){return "SOCKS5 127.0.0.1:1080";}',
            "/chain.pac": 'function FindProxyForURL(u,h){return "SOCKS 127.0.0.1:1080; PROXY 127.0.0.1:2080; DIRECT";}',
            "/direct.pac": 'function FindProxyForURL(u,h){return "DIRECT";}',
        }

        class PacHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = cases[self.path].encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ns-proxy-autoconfig")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), PacHandler)
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            self.assertEqual(
                windows_pac.resolve_windows_pac("https://gql.twitch.tv/gql", auto_config_url=f"http://127.0.0.1:{port}/http.pac"),
                windows_pac.PacResolution(("http://127.0.0.1:2080",), False, True),
            )
            self.assertEqual(
                windows_pac.resolve_windows_pac("https://gql.twitch.tv/gql", auto_config_url=f"http://127.0.0.1:{port}/socks5.pac"),
                windows_pac.PacResolution(("socks5h://127.0.0.1:1080",), False, True),
            )
            self.assertEqual(
                windows_pac.resolve_windows_pac("https://gql.twitch.tv/gql", auto_config_url=f"http://127.0.0.1:{port}/chain.pac"),
                windows_pac.PacResolution(("socks5h://127.0.0.1:1080", "socks4a://127.0.0.1:1080", "http://127.0.0.1:2080"), True, True),
            )
            self.assertEqual(
                windows_pac.resolve_windows_pac("https://gql.twitch.tv/gql", auto_config_url=f"http://127.0.0.1:{port}/direct.pac"),
                windows_pac.PacResolution((), True, True),
            )
            self.assertEqual(
                windows_pac.resolve_windows_pac("https://gql.twitch.tv/gql", auto_config_url="file:///C:/proxy.pac"),
                windows_pac.PacResolution((), False, False),
            )
        finally:
            srv.shutdown()
            srv.server_close()
            thread.join(timeout=1.0)


class SocksAndPacPolicyTests(unittest.TestCase):
    def test_proxies_for_twitch_supports_pac_socks5_pac_direct_and_registry_socks(self):
        ie_pac = windows_pac.WindowsIEProxyConfig(False, "http://127.0.0.1:9999/test.pac", None, None)
        with (
            patch.object(policy.os, "name", "nt"),
            patch.object(policy.request, "getproxies_environment", return_value={}),
            patch.object(policy.request, "proxy_bypass_environment", return_value=False),
            patch.object(policy.windows_pac, "get_windows_ie_proxy_config", return_value=ie_pac),
            patch.object(policy, "_windows_bypasses_twitch", return_value=False),
            patch.object(policy.request, "getproxies_registry", return_value={}),
            patch.object(policy.windows_pac, "resolve_windows_pac", return_value=windows_pac.PacResolution(("socks5h://127.0.0.1:1080",), False, True)),
        ):
            self.assertEqual(policy._proxies_for_twitch(), (("socks5h://127.0.0.1:1080",), False, False))

        with (
            patch.object(policy.os, "name", "nt"),
            patch.object(policy.request, "getproxies_environment", return_value={}),
            patch.object(policy.request, "proxy_bypass_environment", return_value=False),
            patch.object(policy.windows_pac, "get_windows_ie_proxy_config", return_value=ie_pac),
            patch.object(policy.windows_pac, "resolve_windows_pac", return_value=windows_pac.PacResolution((), True, True)),
        ):
            self.assertEqual(policy._proxies_for_twitch(), ((), True, False))

        reg_socks = {"socks": "socks://127.0.0.1:1080", "http": "socks4://127.0.0.1:1080", "https": "socks4://127.0.0.1:1080"}
        with (
            patch.object(policy.os, "name", "nt"),
            patch.object(policy.request, "getproxies_environment", return_value={}),
            patch.object(policy.request, "proxy_bypass_environment", return_value=False),
            patch.object(policy.windows_pac, "get_windows_ie_proxy_config", return_value=windows_pac.WindowsIEProxyConfig(False, None, "socks=127.0.0.1:1080", None)),
            patch.object(policy, "_windows_bypasses_twitch", return_value=False),
            patch.object(policy.request, "getproxies_registry", return_value=reg_socks),
        ):
            self.assertEqual(policy._proxies_for_twitch(), (("socks://127.0.0.1:1080",), False, False))

    def test_auto_route_uses_wpad_when_no_other_proxy_is_configured(self):
        wpad_ie = windows_pac.WindowsIEProxyConfig(True, None, None, None)
        proxy = "http://127.0.0.1:2080"
        with (
            patch.object(policy.os, "name", "nt"),
            patch.object(policy.request, "getproxies_environment", return_value={}),
            patch.object(policy.request, "proxy_bypass_environment", return_value=False),
            patch.object(policy.windows_pac, "get_windows_ie_proxy_config", return_value=wpad_ie),
            patch.object(policy, "_windows_bypasses_twitch", return_value=False),
            patch.object(policy.request, "getproxies_registry", return_value={}),
            patch.object(policy, "known_proxy_listeners", return_value=()),
            patch.object(policy, "_reaches_twitch", return_value=True),
            patch.object(policy.windows_pac, "resolve_windows_pac", return_value=windows_pac.PacResolution((proxy,), False, True)) as wpad_call,
        ):
            self.assertEqual(policy.select_recording_route(), policy.RecordingRoute(proxy, "system"))
        wpad_call.assert_called_once_with("https://gql.twitch.tv/gql", auto_detect=True)

    def test_auto_route_tries_wpad_after_unreachable_pac_or_manual_proxy(self):
        proxy_url = "http://127.0.0.1:2080"
        stale_proxy = "http://127.0.0.1:2081"
        pac_url = "http://127.0.0.1:9999/test.pac"
        unavailable = windows_pac.PacResolution((), False, False)
        stale = windows_pac.PacResolution((stale_proxy,), False, True)
        working = windows_pac.PacResolution((proxy_url,), False, True)

        for url, registry, explicit_result, probes in (
            (None, {"https": stale_proxy}, unavailable, [stale_proxy, proxy_url]),
            (pac_url, {}, unavailable, [proxy_url]),
            (pac_url, {}, stale, [stale_proxy, proxy_url]),
        ):
            with (
                self.subTest(url=url, registry=registry, explicit_result=explicit_result),
                patch.object(policy.os, "name", "nt"),
                patch.object(policy.request, "getproxies_environment", return_value={}),
                patch.object(policy.request, "proxy_bypass_environment", return_value=False),
                patch.object(policy.windows_pac, "get_windows_ie_proxy_config",
                             return_value=windows_pac.WindowsIEProxyConfig(True, url, None, None)),
                patch.object(policy, "_windows_bypasses_twitch", return_value=False),
                patch.object(policy.request, "getproxies_registry", return_value=registry),
                patch.object(policy, "known_proxy_listeners", return_value=()),
                patch.object(policy, "_reaches_twitch", side_effect=lambda candidate: candidate == proxy_url) as verify,
                patch.object(policy.windows_pac, "resolve_windows_pac",
                             side_effect=[explicit_result, working] if url else [working]) as resolve,
            ):
                self.assertEqual(policy.select_recording_route(), policy.RecordingRoute(proxy_url, "system"))
                self.assertEqual([call.args[0] for call in verify.call_args_list], probes)
                self.assertEqual([call.kwargs for call in resolve.call_args_list],
                                 ([{"auto_config_url": url}] if url else []) + [{"auto_detect": True}])

    def test_working_proxy_skips_wpad_and_wpad_direct_skips_local_probes(self):
        from lib.windows_proxy_clients import Listener

        proxy = "http://127.0.0.1:2080"
        listener = Listener("127.0.0.1", 2081, "Throne")
        with (
            patch.object(policy, "_proxies_for_twitch", return_value=((proxy,), False, True)),
            patch.object(policy, "known_proxy_listeners", return_value=(listener,)),
            patch.object(policy, "_reaches_twitch", return_value=True) as verify,
            patch.object(policy.windows_pac, "resolve_windows_pac",
                         return_value=windows_pac.PacResolution((proxy,), True, True)) as resolve,
        ):
            self.assertEqual(policy.select_recording_route(), policy.RecordingRoute(proxy, "system"))
            resolve.assert_not_called()
            verify.reset_mock()
            verify.return_value = False
            self.assertEqual(policy.select_recording_route(), policy.RecordingRoute(None, "windows"))
            verify.assert_called_once_with(proxy)
            resolve.assert_called_once_with("https://gql.twitch.tv/gql", auto_detect=True)

    def test_select_recording_route_falls_back_to_socks5_listener_and_labels_it(self):
        from lib.windows_proxy_clients import Listener

        sock_listener = Listener("127.0.0.1", 10808, "Throne")
        with (
            patch.object(policy, "_proxies_for_twitch", return_value=((), False, False)),
            patch.object(policy, "known_proxy_listeners", return_value=(sock_listener,)),
            patch.object(policy, "_reaches_twitch", side_effect=lambda url: url == "socks5h://127.0.0.1:10808"),
        ):
            route = policy.select_recording_route()
        self.assertEqual(route, policy.RecordingRoute("socks5h://127.0.0.1:10808", "client", "Throne"))

        # Mixed/HTTP listeners always win over SOCKS-only ports.
        http_listener = Listener("127.0.0.1", 2080, "Throne")
        with (
            patch.object(policy, "_proxies_for_twitch", return_value=((), False, False)),
            patch.object(policy, "known_proxy_listeners", return_value=(sock_listener, http_listener)),
            patch.object(policy, "_reaches_twitch", side_effect=lambda url: url in {"http://127.0.0.1:2080", "socks5h://127.0.0.1:10808"}),
        ):
            route_http = policy.select_recording_route()
        self.assertEqual(route_http, policy.RecordingRoute("http://127.0.0.1:2080", "client", "Throne"))

        out = io.StringIO()
        with (
            patch.object(policy, "select_recording_route", return_value=policy.RecordingRoute("socks5h://u:secret@127.0.0.1:10808", "client", "Throne")),
            contextlib.redirect_stdout(out),
        ):
            cmd = recording.configure_live_download(["fake-yt-dlp", "https://www.twitch.tv/demo"])
        self.assertIn("Маршрут записи: SOCKS5-прокси Throne", out.getvalue())
        self.assertNotIn("secret", out.getvalue())
        self.assertEqual(policy.command_proxy_url(cmd), "socks5h://u:secret@127.0.0.1:10808")

    def test_run_yt_dlp_with_retry_bridges_socks_and_switches_to_direct_after_three_failures(self):
        socks_srv = MockSocks5Server(expected_auth=("u", "upstream-secret"))
        socks_url = socks_srv.url(auth=("u", "upstream-secret"))
        chat = Mock(thread=None)
        runtime = Mock(direct_mode=False)
        runtime.session.data = {"session_id": "socks-session", "created_wall_time": 1, "created_monotonic_time": 2}
        runtime.start_segment.return_value = None
        output = io.StringIO()
        launches = []

        def fake_popen(cmd, **kwargs):
            launches.append((list(cmd), dict(kwargs["env"])))
            p = Mock(returncode=1, stdout=io.StringIO())
            p.poll.return_value = 1
            p.wait.return_value = 1
            return p

        try:
            with (
                tempfile.TemporaryDirectory() as folder,
                patch.object(recording, "tempfile", SimpleNamespace(gettempdir=lambda: folder)),
                patch.object(recording.recording_runtime, "RecordingRuntime", return_value=runtime) as runtime_type,
                patch.object(recording, "TwitchLiveChatRecorder", return_value=chat) as chat_type,
                patch.object(recording, "is_chat_recording_enabled", return_value=True),
                patch.object(recording, "get_default_directory", return_value=folder),
                patch.object(recording, "data_dir", return_value=Path(folder)),
                patch.object(recording, "get_ffprobe_path", return_value="ffprobe"),
                patch.object(recording, "check_disk_space", return_value=(10**12, False)),
                patch.object(recording, "play_notification_sound"),
                patch.object(recording, "is_proxy_reachable", return_value=True) as check_proxy,
                patch.object(recording.subprocess, "Popen", side_effect=fake_popen),
                contextlib.redirect_stdout(output),
            ):
                target = str(Path(folder) / "capture.mp4")
                cmd = ["fake-yt-dlp", "-o", target, "--proxy", socks_url]
                self.assertFalse(recording.run_yt_dlp_with_retry(
                    cmd, target, channel_name="fixture_socks", base_delay=0, max_attempts=4,
                    min_duration_seconds=0, post_stream_check_seconds=0,
                ))
                retry_log = (Path(folder) / "logs" / "recording-retries.log").read_text(encoding="utf-8")

            bridge_url = runtime_type.call_args.kwargs["proxy"]
            self.assertTrue(bridge_url.startswith("http://vr:"))
            self.assertEqual(chat_type.call_args.kwargs["proxy"], bridge_url)
            self.assertEqual(check_proxy.call_args_list, [
                ((("127.0.0.1", socks_srv.port),), {"timeout": 1.0})
                for _ in range(3)
            ])
            self.assertEqual([policy.command_proxy_url(c) for c, _ in launches], [bridge_url, bridge_url, bridge_url, ""])
            self.assertTrue(all(env["HTTPS_PROXY"] == bridge_url for _, env in launches[:3]))
            self.assertFalse(set(policy.PROXY_ENV_KEYS) & launches[3][1].keys())

            bridge_secret = bridge_url.split(":", 2)[2].split("@", 1)[0]
            self.assertNotIn("upstream-secret", output.getvalue())
            self.assertNotIn("upstream-secret", retry_log)
            self.assertNotIn(bridge_secret, output.getvalue())
            self.assertNotIn(bridge_secret, retry_log)

            # After 3 failures the bridge must already be closed.
            bridge_port = int(bridge_url.rsplit(":", 1)[1])
            with self.assertRaises(OSError):
                with socket.create_connection(("127.0.0.1", bridge_port), timeout=0.5):
                    pass
        finally:
            socks_srv.close()

    def test_probe_reconnect_and_chat_processing_honor_socks_and_direct_proxy(self):
        socks_srv = MockSocks5Server()
        socks_url = socks_srv.url()
        captured_probe_proxies = []

        class FakeSession:
            def __init__(self):
                self.trust_env = True
                self.proxies = {}

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def post(self, *_a, **_kw):
                captured_probe_proxies.append((self.trust_env, dict(self.proxies)))
                resp = Mock()
                resp.json.return_value = {"data": {"user": {"stream": None}}}
                return resp

        try:
            with patch.object(recording.requests, "Session", FakeSession):
                self.assertEqual(recording.probe_recording_live_status("fixture_socks", proxy_url=socks_url), "offline")
            self.assertEqual(len(captured_probe_proxies), 1)
            self.assertFalse(captured_probe_proxies[0][0])
            self.assertTrue(captured_probe_proxies[0][1]["https"].startswith("http://vr:"))

            with tempfile.TemporaryDirectory() as folder:
                part = Path(folder) / "part2.mp4"
                seen_reconnect = []

                def launch_child(cmd, **kwargs):
                    seen_reconnect.append((list(cmd), dict(kwargs["env"])))
                    part.write_bytes(b"media")
                    p = Mock(returncode=0, stdout=io.StringIO())
                    p.poll.return_value = 0
                    p.wait.return_value = 0
                    return p

                with (
                    patch.object(recording, "tempfile", SimpleNamespace(gettempdir=lambda: folder)),
                    patch.object(recording, "finalize_part_file", side_effect=lambda p: p),
                    patch.object(recording.subprocess, "Popen", side_effect=launch_child),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    result, _ = recording.wait_for_reconnect_and_record(
                        ["fake-yt-dlp", "-o", "unused", "--proxy", socks_url],
                        str(part), 1, 1, "fixture_socks",
                    )
                self.assertEqual(result, str(part))
                reconn_proxy = policy.command_proxy_url(seen_reconnect[0][0])
                self.assertTrue(reconn_proxy.startswith("http://vr:"))
                self.assertEqual(seen_reconnect[0][1]["HTTPS_PROXY"], reconn_proxy)
                bridge_port = int(reconn_proxy.rsplit(":", 1)[1])
                with self.assertRaises(OSError):
                    with socket.create_connection(("127.0.0.1", bridge_port), timeout=0.5):
                        pass

                video = Path(folder) / "demo.mp4"
                video.write_bytes(b"video")
                raw = Path(folder) / "demo_chat.raw.jsonl"
                raw.write_text('{"command":"PRIVMSG","text":"hi"}\n', encoding="utf-8")
                rec = SimpleNamespace(raw_log_path=str(raw), backup_raw_log_path=None, messages_count=1, start_wall_time=10.0)
                with (
                    patch.object(recording, "get_twitch_user_info", return_value=(1, "demo")) as user_info,
                    patch.object(recording, "convert_raw_chat_to_td_json", return_value=None) as convert,
                    patch.object(recording, "get_configured_proxy") as cfg_proxy,
                    patch.object(subprocess, "check_output", return_value=b"1280,720,10"),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    recording.process_chat_for_recording([str(video)], "demo", rec, proxy="")
                cfg_proxy.assert_not_called()
                self.assertEqual(user_info.call_args.kwargs["proxy"], "")
                self.assertEqual(convert.call_args.kwargs["proxy"], "")
        finally:
            socks_srv.close()


if __name__ == "__main__":
    unittest.main()
