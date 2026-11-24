"""Source timing regressions; all network responses and videos are synthetic."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from lib.media_timeline import (
    MAX_MEDIA_BYTES, SOURCE_MARKER, SegmentTimingProbe, derive_source_anchor,
    instrument_download_command, parse_hls_timeline, probe_media_prefix,
)


class PlaylistTimelineTests(unittest.TestCase):
    URL = "https://cdn.example/selected/live.m3u8?token=secret"

    def test_PDT_interpolates_only_within_continuous_timeline(self):
        playlist = """#EXTM3U
#EXT-X-MEDIA-SEQUENCE:50
#EXT-X-PROGRAM-DATE-TIME:2026-11-05T12:00:00.125+00:00
#EXTINF:2.0,
a.ts?signature=first
#EXTINF:3.0,
b.ts
#EXT-X-DISCONTINUITY
#EXTINF:2.0,
c.ts
#EXT-X-PROGRAM-DATE-TIME:2026-11-05T12:02:00.125Z
#EXTINF:2.0,
d.ts
"""
        segments = parse_hls_timeline(playlist, self.URL)
        self.assertEqual([s["sequence"] for s in segments], [50, 51, 53])
        self.assertEqual(segments[1]["pdt"] - segments[0]["pdt"], 2)
        self.assertEqual(segments[2]["discontinuity"], 1)
        self.assertEqual(segments[0]["url"], "https://cdn.example/selected/a.ts?signature=first")

    def test_rejects_missing_timezone_encryption_ranges_and_master_playlists(self):
        base = "#EXTM3U\n#EXT-X-PROGRAM-DATE-TIME:2026-11-05T12:00:00Z\n#EXTINF:2,\na.ts\n"
        for extra in ('#EXT-X-KEY:METHOD=AES-128,URI="key"\n', '#EXT-X-BYTERANGE:188@0\n',
                      '#EXT-X-MAP:URI="init.mp4"\n', '#EXT-X-STREAM-INF:BANDWIDTH=1000\n'):
            with self.subTest(extra=extra):
                self.assertEqual(parse_hls_timeline(base.replace("#EXTINF", extra + "#EXTINF"), self.URL), [])
        self.assertEqual(parse_hls_timeline(base.replace("T12:00:00Z", "T12:00:00"), self.URL), [])
        self.assertTrue(parse_hls_timeline(base.replace("#EXTINF", '#EXT-X-KEY:METHOD=NONE\n#EXTINF'), self.URL))

    def test_gap_is_not_used_as_reference(self):
        text = "#EXTM3U\n#EXT-X-PROGRAM-DATE-TIME:2026-11-05T12:00:00Z\n#EXT-X-GAP\n#EXTINF:2,\na.ts\n#EXTINF:2,\nb.ts\n"
        segments = parse_hls_timeline(text, self.URL)
        self.assertEqual([s["sequence"] for s in segments], [1])

    def test_instrumentation_preserves_recording_and_does_not_duplicate_marker(self):
        command = ["yt-dlp", "https://twitch.tv/test", "-o", "output.mp4"]
        once = instrument_download_command(command)
        twice = instrument_download_command(once)
        self.assertEqual(command[-1], "output.mp4")
        self.assertIn("--no-simulate", once)
        self.assertIn("--no-quiet", once)
        self.assertEqual(sum(SOURCE_MARKER in arg for arg in twice), 1)

    def test_private_marker_is_consumed_even_when_invalid(self):
        probe = SegmentTimingProbe("unused.mp4")
        self.assertFalse(probe.observe_log_line("ordinary progress"))
        self.assertTrue(probe.observe_log_line(SOURCE_MARKER + "not json"))
        self.assertNotIn("not json", json.dumps(probe.snapshot()))
        self.assertTrue(probe.observe_log_line(SOURCE_MARKER + '"file:///private"'))
        self.assertEqual(probe.snapshot()["reason"], "unsupported_source_url")

    def test_finish_wait_and_local_probe_share_one_deadline(self):
        probe = SegmentTimingProbe("unused.mp4")
        probe._thread = Mock()
        probe._references = [{}]
        with patch("lib.media_timeline.time.monotonic", side_effect=[100.0, 100.0, 102.1]), \
                patch("lib.media_timeline.probe_media_prefix") as media_probe:
            probe.finish(timeout=2)
        probe._thread.join.assert_called_once_with(timeout=2)
        media_probe.assert_not_called()


class PacketAnchorTests(unittest.TestCase):
    @staticmethod
    def media(pts_origin, hashes=("a", "b", "c", "d")):
        return {"start_time": pts_origin - 0.02,
                "packets": [{"pts": pts_origin + i * 0.04, "hash": item} for i, item in enumerate(hashes)]}

    def test_PTS_reset_is_not_mistaken_for_clock_difference(self):
        recorded = self.media(1.48)
        source = self.media(501.4)
        reference = {"pdt": 1000.0, "duration": 2.0, "sequence": 12, "discontinuity": 0, "media": source}
        anchor = derive_source_anchor(recorded, [reference])
        self.assertAlmostEqual(anchor["video_start_utc"], 1000.0)
        self.assertEqual(anchor["method"], "hls_pdt_packet_match")
        self.assertEqual(anchor["evidence"]["matched_video_packets"], 4)

    def test_ambiguous_repeated_video_is_not_assigned_a_source_instant(self):
        reference = {"pdt": 1000.0, "duration": 2.0, "sequence": 1, "discontinuity": 0,
                     "media": self.media(100)}
        second = dict(reference, pdt=1002.0, sequence=2)
        self.assertIsNone(derive_source_anchor(self.media(1.4), [reference, second]))

    def test_nonconstant_timestamp_rewrite_is_rejected(self):
        source = self.media(100)
        source["packets"][2]["pts"] += 1.0
        reference = {"pdt": 1000.0, "duration": 2, "sequence": 1, "discontinuity": 0, "media": source}
        self.assertIsNone(derive_source_anchor(self.media(1.4), [reference]))

    def test_nonfinite_source_evidence_is_not_accepted(self):
        for invalid in (float("nan"), float("inf"), True):
            with self.subTest(invalid=invalid):
                reference = {"pdt": invalid, "duration": 2, "sequence": 1, "discontinuity": 0,
                             "media": self.media(100)}
                self.assertIsNone(derive_source_anchor(self.media(1.4), [reference]))

    def test_PTS_wrap_uses_small_signed_offset(self):
        wrap = (1 << 33) / 90000.0
        source = self.media(wrap - 0.04)
        source["packets"] = [{"pts": p["pts"] % wrap, "hash": p["hash"]} for p in source["packets"]]
        source["start_time"] = wrap - 0.06
        reference = {"pdt": 1000, "duration": 2, "sequence": 1, "discontinuity": 0, "media": source}
        self.assertAlmostEqual(derive_source_anchor(self.media(1.4), [reference])["video_start_utc"], 1000)

    def test_unknown_containers_and_oversized_prefixes_are_not_probed(self):
        with patch("lib.media_timeline.subprocess.run") as run:
            self.assertIsNone(probe_media_prefix(b"not a transport stream" * 100))
            self.assertIsNone(probe_media_prefix(b"\x47" * (MAX_MEDIA_BYTES + 1)))
        run.assert_not_called()


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg binaries are required")
class SourceClockIntegrationTests(unittest.TestCase):
    def test_real_remux_with_rebased_PTS_matches_source_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.ts"
            recorded = root / "recorded.mp4.part"  # Actual content is MPEG-TS.
            flags = 0x08000000 if __import__("os").name == "nt" else 0
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25:duration=1",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:v", "libx264", "-bf", "2",
                "-c:a", "aac", "-output_ts_offset", "500", "-f", "mpegts", str(source),
            ], check=True, timeout=10, creationflags=flags)
            subprocess.run(["ffmpeg", "-v", "error", "-i", str(source), "-c", "copy", "-f", "mpegts", str(recorded)],
                           check=True, timeout=10, creationflags=flags)
            source_bytes, recorded_bytes = source.read_bytes(), recorded.read_bytes()
            source_media = probe_media_prefix(source_bytes)
            output_media = probe_media_prefix(recorded_bytes)
            self.assertGreater(source_media["start_time"], 100)
            self.assertLess(output_media["start_time"], 2)
            reference = {"pdt": 1000, "duration": 1, "sequence": 0, "discontinuity": 0, "media": source_media}
            anchor = derive_source_anchor(output_media, [reference])
            self.assertIsNotNone(anchor)
            self.assertAlmostEqual(anchor["video_start_utc"], 1000, places=3)

            manifest_url = "https://cdn.example/live.m3u8?token=DO_NOT_PERSIST"
            playlist = b"#EXTM3U\n#EXT-X-PROGRAM-DATE-TIME:2026-11-05T12:00:00Z\n#EXTINF:1,\nsource.ts?signature=ALSO_PRIVATE\n"
            probe = SegmentTimingProbe(str(root / "recorded.mp4"))
            with patch.object(SegmentTimingProbe, "_fetch_prefix", side_effect=[playlist, source_bytes]):
                self.assertTrue(probe.observe_log_line(SOURCE_MARKER + json.dumps(manifest_url)))
                result = probe.finish(timeout=12)
            self.assertEqual(result["status"], "matched")
            self.assertIsNotNone(result["video_start_utc"])
            self.assertNotIn("DO_NOT_PERSIST", json.dumps(result))
            self.assertNotIn("ALSO_PRIVATE", json.dumps(result))
            self.assertEqual(source.read_bytes(), source_bytes)
            self.assertEqual(recorded.read_bytes(), recorded_bytes)


if __name__ == "__main__":
    unittest.main()
