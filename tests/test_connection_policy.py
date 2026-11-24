"""Direct routing is explicit for downloads and timing probes, without network."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from lib.connection_policy import direct_download_command, download_environment, PROXY_ENV_KEYS
from lib.media_timeline import SegmentTimingProbe
from lib.recording_runtime import RecordingRuntime


class ConnectionPolicyTests(unittest.TestCase):
    def test_direct_command_overrides_all_proxy_spellings_with_explicit_empty_value(self):
        command = ["yt-dlp", "--proxy", "http://old.invalid:80", "--proxy=https://other.invalid:81",
                   "-o", "stream.mp4", "https://www.twitch.tv/example"]
        direct = direct_download_command(command)
        self.assertEqual(direct, ["yt-dlp", "-o", "stream.mp4", "https://www.twitch.tv/example", "--proxy", ""])
        self.assertEqual(command[2], "http://old.invalid:80")
        self.assertEqual(direct_download_command(direct), direct)

    def test_direct_environment_does_not_change_parent_or_leak_case_variants(self):
        with patch.dict(os.environ, {key: "http://old.invalid:80" for key in PROXY_ENV_KEYS}):
            before = dict(os.environ)
            direct = download_environment(direct=True)
            self.assertFalse(set(PROXY_ENV_KEYS) & direct.keys())
            self.assertEqual(dict(os.environ), before)
            self.assertEqual(download_environment(), before)

    def test_next_part_source_probe_inherits_direct_mode(self):
        with tempfile.TemporaryDirectory() as directory, patch("lib.recording_runtime.SegmentTimingProbe") as probe:
            output = str(Path(directory) / "stream.mp4")
            runtime = RecordingRuntime("example", output, proxy=("127.0.0.1", 19999),
                                       directory=Path(directory) / "sessions")
            runtime.start_segment(output)
            self.assertEqual(probe.call_args.kwargs["proxy"], ("127.0.0.1", 19999))
            self.assertFalse(probe.call_args.kwargs["direct"])
            runtime.set_network_mode(direct=True)
            runtime.start_segment(str(Path(directory) / "stream_part2.mp4"))
            self.assertIsNone(probe.call_args.kwargs["proxy"])
            self.assertTrue(probe.call_args.kwargs["direct"])

    def test_direct_probe_ignores_environment_and_stale_explicit_proxy(self):
        fake_session = Mock()
        fake_session.trust_env = True
        fake_session.proxies = {"https": "http://stale.invalid:80"}
        context = Mock()
        context.__enter__ = Mock(return_value=fake_session)
        context.__exit__ = Mock(return_value=False)
        probe = SegmentTimingProbe("unused.mp4", proxy=("stale.invalid", 80), direct=True)
        with patch("requests.Session", return_value=context), \
             patch.object(probe, "_fetch_prefix", return_value=b"#EXTM3U\n"):
            probe._sample_source("https://source.invalid/private.m3u8?token=private")
        self.assertFalse(fake_session.trust_env)
        self.assertEqual(fake_session.proxies, {})
        self.assertNotIn("private", str(probe.snapshot()))


if __name__ == "__main__":
    unittest.main()
