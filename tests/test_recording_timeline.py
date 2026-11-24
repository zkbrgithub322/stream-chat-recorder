"""Synchronization evidence selection without Twitch or real recordings."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lib.recording_session import RecordingSession, load_session
from lib.recording_timeline import SegmentObservation, resolve_video_timing
from lib.recording_runtime import (BROADCAST_MARKER, RecordingRuntime,
                                   recorded_broadcast_age_seconds, recorded_media_duration_seconds,
                                   recorded_media_interval, recorded_progress_duration_seconds)


class Clock:
    def __init__(self):
        self.wall = 1_700_000_000.0
        self.mono = 100.0

    def advance(self, seconds, clock_adjustment=0):
        self.wall += seconds + clock_adjustment
        self.mono += seconds


class RecordingTimelineTests(unittest.TestCase):
    def test_video_status_uses_watchdog_growth_and_throttles_disk_queries(self):
        clock = Clock()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "first.mp4"
            second = root / "second.mp4"
            remote = root / "other" / "third.mp4"
            runtime = RecordingRuntime("alice", first, directory=root / "sessions")
            probes = [SimpleNamespace(free=500), OSError("volume unavailable"), SimpleNamespace(free=700)]
            with patch("lib.recording_runtime.time.monotonic", side_effect=lambda: clock.mono), \
                    patch("lib.recording_runtime.shutil.disk_usage", side_effect=probes) as disk, \
                    patch("lib.recording_runtime.print", create=True) as publish:
                runtime.report_video_status(first, 1, 0, None)
                clock.advance(1)
                runtime.report_video_status(first, 1, 1000, clock.mono)
                clock.advance(1)
                runtime.report_video_status(first, 1, 1000, clock.mono - 1)
                runtime.report_video_status(second, 2, 0, None)
                clock.advance(8)
                runtime.report_video_status(second, 2, 0, None)
                runtime.report_video_status(remote, 3, 2000, clock.mono)

            self.assertEqual([call.args[0] for call in publish.call_args_list], [
                "[VIDEO_STATUS] part=1 bytes=0 age=unknown free=500",
                "[VIDEO_STATUS] part=1 bytes=1000 age=1 free=500",
                "[VIDEO_STATUS] part=2 bytes=0 age=unknown free=500",
                "[VIDEO_STATUS] part=2 bytes=0 age=unknown free=unknown",
                "[VIDEO_STATUS] part=3 bytes=2000 age=0 free=700",
            ])
            self.assertTrue(all(call.kwargs == {"flush": True} for call in publish.call_args_list))
            self.assertEqual([call.args[0] for call in disk.call_args_list],
                             [os.path.normcase(str(root)), os.path.normcase(str(root)),
                              os.path.normcase(str(remote.parent))])

    def test_saved_duration_uses_ffprobe_and_media_progress_instead_of_wait_time(self):
        with tempfile.TemporaryDirectory() as directory:
            clock, output, session, _, observer = self.create(directory, from_start=True)
            clock.advance(7200)
            output.write_bytes(b"test fixture for a mocked probe")
            observer.observe_line("out_time_us=90000000")
            metadata = {"streams": [{"codec_type": "video", "duration": "92.5"}],
                        "format": {"duration": "93.0"}}
            completed = subprocess.CompletedProcess([], 0, stdout=json.dumps(metadata).encode())
            with patch("lib.recording_runtime.subprocess.run", return_value=completed) as ffprobe:
                self.assertEqual(recorded_media_duration_seconds(output, "custom-ffprobe", session=session), 92.5)
            command = ffprobe.call_args.args[0]
            self.assertEqual(command[0], "custom-ffprobe")
            self.assertEqual(command[-1], str(output))
            self.assertEqual(ffprobe.call_args.kwargs["timeout"], 4.0)
            with patch("lib.recording_runtime.subprocess.run", side_effect=subprocess.TimeoutExpired(command, 4.0)):
                self.assertIsNone(recorded_media_duration_seconds(output))
                self.assertEqual(recorded_media_duration_seconds(output, session=session), 90.0)
            observer.observe_line("out_time_us=1000000")
            self.assertIsNone(recorded_progress_duration_seconds(session, output))

    def test_broadcast_age_and_coverage_require_valid_source_end_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            clock, output, session, _, observer = self.create(directory)
            started = 1_700_000_000.0
            observer.note_broadcast("12345", started)
            observer.observe_line("out_time_us=10000000")
            self.assertIsNone(recorded_broadcast_age_seconds(session, output, 30))
            self.assertIsNone(recorded_media_interval(session, output, 30))
            observer.finish(anchor={"video_start_utc": started + 5400,
                                    "method": "hls_pdt_packet_match"})
            self.assertEqual(recorded_broadcast_age_seconds(session, output, 30), 5430)
            self.assertEqual(recorded_media_interval(session, output, 30), (started + 5400, started + 5430))
            self.assertIsNone(recorded_broadcast_age_seconds(session, output, float("inf")))
            observer.observe_line("out_time_us=1000000")
            self.assertIsNone(recorded_broadcast_age_seconds(session, output, 30))
            self.assertIsNone(recorded_media_interval(session, output, 30))

    def test_ytdlp_template_emits_live_broadcast_metadata_as_an_object(self):
        try:
            from yt_dlp import YoutubeDL
        except ImportError:
            self.skipTest("yt-dlp package unavailable")
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "stream.mp4"
            runtime = RecordingRuntime("alice", output, directory=Path(directory) / "sessions")
            part = runtime.start_segment(output)
            command = part.command(["yt-dlp", "https://www.twitch.tv/alice", "-o", str(output)])
            repeated_command = part.command(command)
            self.assertEqual(sum(BROADCAST_MARKER in arg for arg in repeated_command), 1)
            template = next(arg.split(":", 1)[1] for arg in command if BROADCAST_MARKER in arg)
            with YoutubeDL({"quiet": True}, auto_init=False) as downloader:
                metadata = {"extractor_key": "TwitchVod", "id": "12345", "is_live": True,
                            "timestamp": 1_700_000_000}
                self.assertTrue(part.observe_line(downloader.evaluate_outtmpl(template, metadata)))
                self.assertNotIn("timing", runtime.session.data["segments"][0])
                metadata["extractor_key"] = "TwitchStream"
                self.assertTrue(part.observe_line(downloader.evaluate_outtmpl(template, metadata)))
            broadcast = load_session(runtime.session.journal_path)["segments"][0]["timing"]["broadcast"]
            self.assertEqual(broadcast, {"stream_id": "12345", "started_utc": 1_700_000_000.0})

    def test_initial_source_anchor_warns_about_midpart_progress_reset(self):
        with tempfile.TemporaryDirectory() as directory:
            clock, output, session, segment, observer = self.create(directory)
            observer.observe_line("out_time_us=12000000")
            clock.advance(1)
            observer.observe_line("out_time_us=1000000")
            observer.finish(anchor={"video_start_utc": 1_700_000_000.0,
                                    "method": "hls_pdt_packet_match"})
            timing = resolve_video_timing(session, output, 60)
            self.assertEqual(timing["start_wall_time"], 1_700_000_000.0)
            self.assertEqual(timing["confidence"], "initial_anchor_only")
            self.assertIn("internal gap", timing["warning"])

    def create(self, directory, from_start=False):
        clock = Clock()
        output = Path(directory) / "stream.mp4"
        session = RecordingSession("alice", output, from_start=from_start,
                                   clock=lambda: clock.wall, monotonic=lambda: clock.mono,
                                   directory=Path(directory) / "sessions")
        segment = session.begin_segment(output)
        observation = SegmentObservation(session, segment, output)
        return clock, output, session, segment, observation

    def test_wait_start_and_mtime_do_not_move_stored_media_progress_origin(self):
        with tempfile.TemporaryDirectory() as directory:
            clock, output, session, segment, observer = self.create(directory)
            clock.advance(7200)
            partial = Path(str(output) + ".part")
            partial.write_bytes(b"media")
            observer.sample()
            clock.advance(12)
            observer.observe_line("frame=300 fps=30 time=00:00:10.00 bitrate=5000kbits/s")
            observer.finish(media_duration=60)
            expected = clock.wall - 10
            first = resolve_video_timing(session, output, 60, legacy_mtime=1234)
            second = resolve_video_timing(load_session(session.journal_path), output, 60, legacy_mtime=9999999999)
            self.assertEqual(first["start_wall_time"], expected)
            self.assertEqual(second["start_wall_time"], expected)
            self.assertEqual(first["method"], "observed_media_progress")
            self.assertEqual(first["confidence"], "estimated")
            self.assertIsNone(first["uncertainty_seconds"])
            self.assertIn("latency", first["warning"])
            self.assertEqual(session.data["segments"][0]["first_media_monotonic_time"], 7300)

    def test_network_stall_does_not_shift_a_previously_observed_progress_origin(self):
        with tempfile.TemporaryDirectory() as directory:
            clock, output, session, segment, observer = self.create(directory)
            clock.advance(10)
            observer.observe_line("out_time_us=5000000")
            expected = clock.wall - 5
            clock.advance(60)
            observer.observe_line("out_time_us=5000000")  # Duplicate time while stalled.
            clock.advance(5)
            observer.observe_line("out_time_us=10000000")
            observer.finish()
            result = resolve_video_timing(session, output, 10, legacy_mtime=clock.wall)
            self.assertEqual(result["start_wall_time"], expected)

    def test_from_start_requires_source_time_or_reports_legacy_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            clock, output, session, segment, observer = self.create(directory, from_start=True)
            clock.advance(5)
            output.write_bytes(b"historical video downloading faster than realtime")
            observer.sample()
            observer.observe_line("time=01:00:00.00")
            observer.finish()
            result = resolve_video_timing(session, output, 3600, legacy_mtime=clock.wall)
            self.assertEqual(result["method"], "legacy_mtime")
            self.assertEqual(result["start_wall_time"], clock.wall - 3600)
            self.assertIn("historical", result["warning"])
            absent = resolve_video_timing(session, output, 3600)
            self.assertIsNone(absent["start_wall_time"])
            self.assertEqual(absent["method"], "unavailable")

    def test_source_format_zero_anchor_wins_over_all_receipt_estimates(self):
        with tempfile.TemporaryDirectory() as directory:
            clock, output, session, segment, observer = self.create(directory, from_start=True)
            clock.advance(7200)
            observer.observe_line("time=00:10:00.00")
            observer.finish(anchor={"video_start_utc": 1_699_990_000.25,
                                    "method": "hls_pdt_pts", "uncertainty_seconds": 0.05})
            renamed = Path(directory) / "stream_part1.mp4"
            session.rename_segment(output, renamed)
            result = resolve_video_timing(session, renamed, 900, legacy_mtime=clock.wall)
            self.assertEqual(result["start_wall_time"], 1_699_990_000.25)
            self.assertEqual(result["method"], "hls_pdt_pts")
            self.assertEqual(result["confidence"], "high")
            self.assertEqual(result["uncertainty_seconds"], 0.05)
            self.assertIsNone(result["warning"])

    def test_interrupted_partial_media_retains_its_stored_source_anchor(self):
        with tempfile.TemporaryDirectory() as directory:
            clock, output, session, segment, observer = self.create(directory)
            partial = Path(str(output) + ".part")
            partial.write_bytes(b"unfinalized source media")
            clock.advance(5)
            observer.sample()
            observer.finish(anchor={"video_start_utc": 1_699_990_000.25, "method": "hls_pdt_pts"})
            stored = load_session(session.journal_path)
            for mtime in (1234, 9_999_999_999):
                result = resolve_video_timing(stored, partial, 60, legacy_mtime=mtime)
                self.assertEqual(result["start_wall_time"], 1_699_990_000.25)
                self.assertEqual(result["method"], "hls_pdt_pts")
            # Deterministic partial matching also works if a crash prevented
            # the final growth observation from reaching the durable snapshot.
            del stored["segments"][0]["timing"]["last_file_growth"]
            for candidate in (str(output) + ".part", str(output.with_suffix(".part")),
                              str(output.with_suffix(".ts.part"))):
                result = resolve_video_timing(stored, candidate, 60, legacy_mtime=1234)
                self.assertEqual(result["start_wall_time"], 1_699_990_000.25)
            unrelated = resolve_video_timing(stored, str(output) + ".other.part", 60, legacy_mtime=1234)
            self.assertEqual(unrelated["method"], "legacy_mtime")

    def test_recorded_actual_growth_path_matches_without_changing_aliases(self):
        with tempfile.TemporaryDirectory() as directory:
            clock, output, session, segment, observer = self.create(directory)
            observer.finish(anchor={"video_start_utc": 1_699_990_000.25})
            stored = session.snapshot()
            actual = str(Path(directory) / "captured-media.ts.partial")
            stored["segments"][0]["timing"]["last_file_growth"] = {"path": actual}
            result = resolve_video_timing(stored, actual, 60, legacy_mtime=1234)
            self.assertEqual(result["start_wall_time"], 1_699_990_000.25)
            self.assertNotIn(actual, stored["segments"][0]["aliases"])

    def test_wall_clock_jump_is_normalized_using_session_monotonic_observations(self):
        with tempfile.TemporaryDirectory() as directory:
            clock, output, session, segment, observer = self.create(directory)
            clock.advance(10)
            observer.observe_line("time=00:00:08.00")
            expected = clock.wall - 8
            clock.advance(10, clock_adjustment=-120)
            observer.observe_line("time=00:00:18.00")
            observer.finish()
            result = resolve_video_timing(session, output, 20, legacy_mtime=clock.wall)
            self.assertEqual(result["start_wall_time"], expected)
            self.assertIn("clock change", result["warning"])
            self.assertEqual(len(session.data["clock_events"]), 1)

    def test_only_new_media_bytes_count_not_destination_or_download_elapsed(self):
        with tempfile.TemporaryDirectory() as directory:
            clock, output, session, segment, observer = self.create(directory)
            observer.observe_line(f"[download] Destination: {output}")
            observer.observe_line("[download] 3.00MiB at 2.10MiB/s (00:50)")
            self.assertIsNone(session.data["segments"][0]["first_media_wall_time"])
            output.write_bytes(b"new media")
            observer.observe_line("[download] 3.00MiB at 2.10MiB/s (00:50)")
            self.assertIsNotNone(session.data["segments"][0]["first_media_wall_time"])
            self.assertEqual(session.data["segments"][0]["timing"]["progress_samples"], [])

    def test_existing_output_is_a_baseline_not_media_from_new_attempt(self):
        with tempfile.TemporaryDirectory() as directory:
            clock, output, session, segment, unused = self.create(directory)
            output.write_bytes(b"prior partial")
            observer = SegmentObservation(session, segment, output)
            observer.sample()
            self.assertIsNone(session.data["segments"][0]["first_media_wall_time"])
            with output.open("ab") as file:
                file.write(b"new")
            observer.sample()
            self.assertIsNotNone(session.data["segments"][0]["first_media_wall_time"])

    def test_progress_samples_are_bounded_and_durable_writes_are_throttled(self):
        with tempfile.TemporaryDirectory() as directory:
            clock, output, session, segment, observer = self.create(directory)
            observer.observe_line("out_time_us=1000000")
            with patch.object(session, "save", wraps=session.save) as save:
                for index in range(100):
                    clock.advance(0.1)
                    observer.observe_line(f"out_time_us={2_000_000 + index * 100_000}")
                self.assertLessEqual(save.call_count, 1)
            timing = session.data["segments"][0]["timing"]
            self.assertEqual(len(timing["progress_samples"]), 64)
            self.assertIn("best_progress_sample", timing)
            observer.finish()
            durable = load_session(session.journal_path)["segments"][0]["timing"]
            self.assertEqual(durable["progress_samples"][-1]["media_elapsed_seconds"], 11.9)

    def test_unavailable_source_probe_reason_is_not_lost(self):
        with tempfile.TemporaryDirectory() as directory:
            clock, output, session, segment, observer = self.create(directory)
            observer.finish(anchor={"status": "unavailable", "reason": "No PROGRAM-DATE-TIME"})
            evidence = load_session(session.journal_path)["segments"][0]["timing"]
            self.assertEqual(evidence["source_probe"]["reason"], "No PROGRAM-DATE-TIME")
            self.assertNotIn("source_anchor", evidence)

    def test_corrupt_nonfinite_source_evidence_is_not_used_or_written(self):
        with tempfile.TemporaryDirectory() as directory:
            clock, output, session, segment, observer = self.create(directory)
            observer.finish(anchor={"video_start_utc": float("nan")})
            self.assertEqual(load_session(session.journal_path)["segments"][0]["timing"]["source_probe"]["status"], "invalid")
            data = session.snapshot()
            data["segments"][0]["timing"]["source_anchor"] = {"video_start_utc": float("inf")}
            result = resolve_video_timing(data, output, 60, legacy_mtime=1000)
            self.assertEqual(result["method"], "legacy_mtime")
            corrupt = Path(directory) / "corrupt.json"
            corrupt.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_session(corrupt)

    def test_progress_reset_or_absolute_pts_cannot_masquerade_as_relative_time(self):
        with tempfile.TemporaryDirectory() as directory:
            clock, output, session, segment, observer = self.create(directory)
            observer.observe_line("time=05:00:00.00")
            result = resolve_video_timing(session, output, 60, legacy_mtime=1000)
            self.assertEqual(result["method"], "legacy_mtime")
            observer.observe_line("time=00:00:10.00")
            result = resolve_video_timing(session, output, 60, legacy_mtime=1000)
            self.assertEqual(result["method"], "legacy_mtime")
            self.assertIn("progress reset", result["warning"])

    def test_legacy_recording_has_explicit_low_confidence_fallback(self):
        result = resolve_video_timing(None, "old.mp4", 120, legacy_mtime=1000)
        self.assertEqual(result["start_wall_time"], 880)
        self.assertEqual(result["confidence"], "low")
        self.assertIsNone(result["session_id"])


if __name__ == "__main__":
    unittest.main()
