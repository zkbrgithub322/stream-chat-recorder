from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from lib import tool_setup


class Download:
    def __init__(self, data=b"", location=None):
        self.data = data
        self.is_redirect = location is not None
        self.headers = {"Location": location} if location is not None else {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def raise_for_status(self):
        pass

    def iter_content(self, *, chunk_size):
        yield self.data


@unittest.skipUnless(sys.platform == "win32", "Windows tool cache lock")
class ToolSetupTests(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(TemporaryDirectory())
        self.profile = Path(scratch)
        self.cache = self.profile / "tools"
        self.enterContext(patch.object(tool_setup, "data_dir", return_value=self.profile))
        self.test_tools = {}
        self.enterContext(patch.object(tool_setup, "_TOOLS", self.test_tools))
        self.session = self.enterContext(patch.object(tool_setup.requests, "Session")).return_value.__enter__.return_value

    def package(self, files, *, archive=False, extra=None):
        members = tuple(
            tool_setup._File(name, len(body), sha256(body).hexdigest()) for name, body in files.items()
        )
        if archive:
            output = BytesIO()
            with ZipFile(output, "w") as zipped:
                for name, body in {**files, **(extra or {})}.items():
                    zipped.writestr(name, body)
            contents = output.getvalue()
        else:
            contents = next(iter(files.values()))
        package = tool_setup._Package(
            "test-ffmpeg" if archive else "test-yt-dlp",
            "1.0",
            "https://github.com/user/project/releases/download/v1/asset",
            len(contents),
            sha256(contents).hexdigest(),
            members,
            archive=archive,
        )
        for member in members:
            if member.name.endswith(".exe"):
                self.test_tools[member.name.removesuffix(".exe")] = package
        return package, contents

    def test_fetches_ffmpeg_pair_once_for_concurrent_requests(self):
        package, contents = self.package(
            {"extracted/bin/ffmpeg.exe": b"mpeg", "extracted/bin/ffprobe.exe": b"probe",
             "extracted/LICENSE": b"license"},
            archive=True,
            extra={"../unexpected.exe": b"never extracted"},
        )
        self.session.get.return_value = Download(contents)
        notices = Mock()
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(tool_setup.ensure_tools, ["ffmpeg"], notify=notices)
            second = pool.submit(tool_setup.ensure_tools, ["ffprobe"], notify=notices)
            first.result(timeout=5)
            second.result(timeout=5)
        target = self.cache / package.directory
        self.assertEqual(Path(tool_setup.cached_tool("FFMPEG.EXE")), target / "ffmpeg.exe")
        self.assertEqual(Path(tool_setup.cached_tool("ffprobe")), target / "ffprobe.exe")
        self.assertEqual({item.name for item in target.iterdir()}, {"ffmpeg.exe", "ffprobe.exe", "LICENSE"})
        self.assertFalse((self.cache / "unexpected.exe").exists())
        self.session.get.assert_called_once()
        self.assertEqual(notices.call_count, 2)

    def test_reports_download_installation_and_cache_readiness(self):
        package, contents = self.package(
            {"extracted/bin/ffmpeg.exe": b"mpeg", "extracted/bin/ffprobe.exe": b"probe",
             "extracted/LICENSE": b"license"},
            archive=True,
        )
        self.session.get.return_value = Download(contents)
        events = []

        def on_progress(event):
            events.append(event)
            if event.phase == "ready":
                self.assertIsNotNone(tool_setup.cached_tool("ffmpeg"))
                self.assertIsNotNone(tool_setup.cached_tool("ffprobe"))

        tool_setup.ensure_tools(["ffmpeg", "ffprobe"], progress=on_progress)
        download = [event for event in events if event.phase == "downloading"]
        installation = [event for event in events if event.phase == "installing"]
        self.assertEqual(set(event.tool for event in events), {package.label})
        self.assertEqual([event.phase for event in (events[0], events[-1])], ["downloading", "ready"])
        self.assertEqual((download[0].completed, download[-1].completed), (0, len(contents)))
        self.assertTrue(all(event.total == len(contents) for event in download))
        installed_size = sum(member.size for member in package.files)
        self.assertEqual((installation[0].completed, installation[-1].completed), (0, installed_size))
        self.assertTrue(all(event.total == installed_size for event in installation))
        self.assertLess(events.index(download[-1]), events.index(installation[0]))
        self.assertLess(events.index(installation[-1]), len(events) - 1)

        events.clear()
        tool_setup.ensure_tools(["ffprobe"], progress=on_progress)
        self.assertEqual(events, [tool_setup.ToolSetupProgress(package.label, "ready", 1, 1)])
        self.session.get.assert_called_once()

    def test_bad_download_and_interruption_leave_no_published_binary(self):
        package, contents = self.package({"yt-dlp.exe": b"approved"})
        self.session.get.return_value = Download(b"changed!")
        with self.assertRaises(OSError):
            tool_setup.ensure_tools(["yt-dlp"])
        self.assertIsNone(tool_setup.cached_tool("yt-dlp"))
        self.assertFalse((self.cache / package.directory).exists())
        self.assertFalse(list(self.cache.glob(".tool-download-*")))

        response = Download(contents)
        interrupted = False

        def chunks(*, chunk_size):
            nonlocal interrupted
            interrupted = True
            yield contents

        response.iter_content = chunks
        self.session.get.return_value = response
        with self.assertRaises(InterruptedError):
            tool_setup.ensure_tools(["yt-dlp"], should_stop=lambda: interrupted)
        self.assertFalse((self.cache / package.directory).exists())
        self.assertFalse(list(self.cache.glob(".tool-download-*")))

        self.session.get.return_value = Download(contents)
        tool_setup.ensure_tools(["yt-dlp"])
        self.assertEqual(Path(tool_setup.cached_tool("yt-dlp")).read_bytes(), contents)

    def test_stop_interrupts_wait_for_another_installer(self):
        package, _ = self.package({"yt-dlp.exe": b"trusted"})
        self.cache.mkdir()
        lock = self.cache / f".{package.directory}.lock"
        stop = Mock(side_effect=(False, True))
        events = []
        with tool_setup._install_lock(lock, None), ThreadPoolExecutor(max_workers=1) as pool:
            waiting = pool.submit(tool_setup.ensure_tools, ["yt-dlp"], should_stop=stop, progress=events.append)
            with self.assertRaises(InterruptedError):
                waiting.result(timeout=5)
        self.assertEqual(events, [tool_setup.ToolSetupProgress(package.label, "waiting", 0, 0)])
        self.session.get.assert_not_called()

    def test_rejects_redirect_to_other_host_or_insecure_transport(self):
        package, _ = self.package({"yt-dlp.exe": b"trusted"})
        for location in ("https://unrelated.example/asset", "http://github.com/binary"):
            with self.subTest(location=location):
                self.session.get.reset_mock()
                self.session.get.return_value = Download(location=location)
                with self.assertRaises(OSError):
                    tool_setup.ensure_tools(["yt-dlp"])
                self.session.get.assert_called_once()
                self.assertFalse((self.cache / package.directory).exists())

    def test_uses_allowed_release_asset_redirect(self):
        _, contents = self.package({"yt-dlp.exe": b"trusted"})
        final_url = "https://release-assets.githubusercontent.com/id/asset"
        self.session.get.side_effect = [Download(location=final_url), Download(contents)]
        tool_setup.ensure_tools(["yt-dlp"])
        self.assertEqual(self.session.get.call_args.args[0], final_url)

    def test_verifies_cache_before_reuse_and_recovers_invalid_file(self):
        package, contents = self.package({"yt-dlp.exe": b"trusted"})
        self.session.get.return_value = Download(contents)
        tool_setup.ensure_tools(["yt-dlp"])
        first = Path(tool_setup.cached_tool("yt-dlp"))
        first.write_bytes(b"corrupt")
        self.assertIsNone(tool_setup.cached_tool("yt-dlp"))
        tool_setup.ensure_tools(["yt-dlp"])
        self.assertEqual(first.read_bytes(), contents)
        self.assertEqual(self.session.get.call_count, 2)
        preserved, = self.cache.glob(f".{package.directory}.previous-*")
        self.assertEqual((preserved / first.name).read_bytes(), b"corrupt")
