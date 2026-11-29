"""Regression tests for avatar download hardening and the single-EXE Win32 manifest."""

from http.client import HTTPResponse
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch, sentinel
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

from PIL import Image

from lib import twitch_user_service


class _FakeHttpResponse:
    def __init__(self, payload: bytes, *, final_url: str, content_length: str | None = None):
        self._stream = io.BytesIO(payload)
        self._final_url = final_url
        self.headers = {}
        if content_length is not None:
            self.headers["Content-Length"] = content_length

    def geturl(self) -> str:
        return self._final_url

    def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self._stream.close()
        return False


class SecurityHardeningTests(unittest.TestCase):
    def test_load_avatar_rejects_non_https_and_malformed_urls(self):
        invalid_urls = (
            "http://example.com/avatar.png",
            "file:///C:/Windows/win.ini",
            "https://example.com/avatar with space.png",
            "https://example.com/avatar\n.png",
            "https:///missing-host.png",
        )
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "streamer.png"
            with (
                patch.object(twitch_user_service, "get_cached_avatar_path", return_value=str(cache_file)),
                patch.object(urllib.request, "build_opener") as build_opener,
            ):
                for bad_url in invalid_urls:
                    with self.subTest(url=bad_url):
                        img = twitch_user_service.load_avatar_image("streamer", bad_url)
                        self.assertEqual(img.size, (54, 54))
                build_opener.assert_not_called()
            self.assertFalse(cache_file.exists())

    def test_redirect_handler_blocks_downgrade_and_excess_redirects(self):
        handler = twitch_user_service._HttpsOnlyRedirectHandler()
        base_req = urllib.request.Request("https://cdn.example.com/start.png")
        with self.assertRaises(urllib.error.URLError):
            handler.redirect_request(base_req, None, 302, "Found", {}, "http://cdn.example.com/down.png")
        with self.assertRaises(urllib.error.URLError):
            handler.redirect_request(base_req, None, 302, "Found", {}, "file:///etc/passwd")

        current_req = urllib.request.Request("https://cdn.example.com/0.png")
        for idx in range(1, twitch_user_service._MAX_AVATAR_REDIRECTS + 1):
            current_req = handler.redirect_request(
                current_req, None, 302, "Found", {}, f"https://cdn.example.com/{idx}.png"
            )
            self.assertIsNotNone(current_req)
        with self.assertRaises(urllib.error.URLError):
            handler.redirect_request(current_req, None, 302, "Found", {}, "https://cdn.example.com/over.png")

    def test_redirect_handler_closes_response_without_reading_body(self):
        class HeaderOnlyStream(io.BytesIO):
            def read(self, size=-1):
                raise AssertionError("The redirect body must not be read")

        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                stream = HeaderOnlyStream(
                    f"HTTP/1.1 {status} Redirect\r\nLocation: /avatar.png\r\nContent-Length: 1\r\n\r\n".encode("ascii")
                )
                connection = Mock()
                connection.makefile.return_value = stream
                request = urllib.request.Request("https://cdn.example.com/start.png")
                request.timeout = 5.0
                opener = Mock()
                opener.open.return_value = sentinel.avatar_response
                handler = twitch_user_service._HttpsOnlyRedirectHandler()
                handler.add_parent(opener)

                with HTTPResponse(connection) as response:
                    response.begin()
                    result = getattr(handler, f"http_error_{status}")(
                        request, response, status, response.reason, response.headers
                    )
                    self.assertTrue(stream.closed)

                self.assertIs(result, sentinel.avatar_response)
                redirected = opener.open.call_args.args[0]
                self.assertEqual(redirected.full_url, "https://cdn.example.com/avatar.png")

    def test_download_avatar_enforces_size_limit_from_header_and_stream(self):
        too_big = str(twitch_user_service._MAX_AVATAR_BYTES + 1)

        class _HeaderOpener:
            def open(self, req, timeout=5.0):
                return _FakeHttpResponse(b"ok", final_url=req.full_url, content_length=too_big)

        with patch.object(urllib.request, "build_opener", return_value=_HeaderOpener()):
            with self.assertRaises(ValueError):
                twitch_user_service._download_avatar_bytes("https://cdn.example.com/header.png")

        oversized_payload = b"x" * (twitch_user_service._MAX_AVATAR_BYTES + 1024)

        class _StreamOpener:
            def open(self, req, timeout=5.0):
                return _FakeHttpResponse(oversized_payload, final_url=req.full_url, content_length=None)

        with patch.object(urllib.request, "build_opener", return_value=_StreamOpener()):
            with self.assertRaises(ValueError):
                twitch_user_service._download_avatar_bytes("https://cdn.example.com/stream.png")

    def test_load_avatar_caches_valid_https_png_atomically(self):
        buf = io.BytesIO()
        Image.new("RGB", (64, 64), (145, 70, 255)).save(buf, format="PNG")
        png_bytes = buf.getvalue()

        class _ValidOpener:
            def open(self, req, timeout=5.0):
                return _FakeHttpResponse(png_bytes, final_url=req.full_url, content_length=str(len(png_bytes)))

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            cache_file = cache_dir / "valid_user.png"
            with (
                patch.object(twitch_user_service, "get_cached_avatar_path", return_value=str(cache_file)),
                patch.object(urllib.request, "build_opener", return_value=_ValidOpener()),
            ):
                avatar = twitch_user_service.load_avatar_image(
                    "valid_user", "https://cdn.example.com/avatar.png", is_live=True
                )
            self.assertEqual(avatar.size, (54, 54))
            self.assertTrue(cache_file.is_file())
            self.assertEqual(list(cache_dir.glob("*.tmp")), [])

    def test_single_launcher_manifest_declares_as_invoker(self):
        manifest_path = Path(__file__).resolve().parents[1] / "packaging" / "single" / "StreamChatRecorder.manifest"
        text = manifest_path.read_text(encoding="utf-8")
        self.assertNotIn("requireAdministrator", text)
        self.assertNotIn("highestAvailable", text)
        root = ET.fromstring(text)
        exec_level = next(
            (el for el in root.iter()
             if el.tag == "requestedExecutionLevel" or el.tag.endswith("}requestedExecutionLevel")),
            None,
        )
        self.assertIsNotNone(exec_level)
        self.assertEqual(exec_level.attrib.get("level"), "asInvoker")
        self.assertEqual(exec_level.attrib.get("uiAccess"), "false")
        supported_os = next(
            (el for el in root.iter() if el.tag == "supportedOS" or el.tag.endswith("}supportedOS")),
            None,
        )
        self.assertIsNotNone(supported_os)
        self.assertEqual(supported_os.attrib.get("Id"), "{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}")


if __name__ == "__main__":
    unittest.main()
