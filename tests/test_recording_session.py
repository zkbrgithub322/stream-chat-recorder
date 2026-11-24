"""Recording journal regressions; all archives/media stay inside temporary dirs."""

import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from lib.recording_session import RecordingSession, get_session_directory, load_session


class Clock:
    def __init__(self, wall=1_700_000_000.0, mono=100.0):
        self.wall = wall
        self.mono = mono

    def advance(self, seconds, wall_adjustment=0.0):
        self.wall += seconds + wall_adjustment
        self.mono += seconds


class RecordingSessionTests(unittest.TestCase):
    def make_session(self, directory, clock=None, **kwargs):
        clock = clock or Clock()
        return RecordingSession("#Alice", Path(directory) / "stream.mp4",
                                directory=Path(directory) / "sessions",
                                clock=lambda: clock.wall, monotonic=lambda: clock.mono,
                                **kwargs)

    def test_wait_and_media_observations_survive_load_and_file_mtime_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            clock = Clock()
            video = Path(directory) / "stream.mp4"
            video.write_bytes(b"original video")
            raw = Path(directory) / "chat.raw.jsonl"
            raw.write_text('{"text":"permanent"}\n', encoding="utf-8")
            session = self.make_session(directory, clock, raw_chat_path=raw, from_start=True)
            segment_id = session.begin_segment(video)
            clock.advance(7200)  # The streamer can stay offline for hours.
            session.note_first_media(segment_id)
            first_wall = clock.wall
            clock.advance(30)
            session.note_first_media(segment_id)  # Must not move the original anchor.
            session.finish_segment(segment_id, returncode=0)
            session.finish()
            os.utime(video, (1234, 1234))
            data = load_session(session.journal_path)
            self.assertEqual(data["channel"], "alice")
            self.assertTrue(data["from_start"])
            self.assertEqual(data["segments"][0]["first_media_wall_time"], first_wall)
            self.assertEqual(data["segments"][0]["first_media_monotonic_time"], 7300.0)
            self.assertEqual(data["segments"][0]["started_monotonic_time"], 100.0)
            self.assertEqual(data["segments"][0]["ended_monotonic_time"], 7330.0)
            self.assertEqual(video.read_bytes(), b"original video")
            self.assertIn("permanent", raw.read_text(encoding="utf-8"))

    def test_parts_and_failed_attempts_keep_distinct_observations_and_aliases(self):
        with tempfile.TemporaryDirectory() as directory:
            clock = Clock()
            session = self.make_session(directory, clock)
            original = str(Path(directory) / "stream.mp4")
            first = session.begin_segment(original)
            clock.advance(10)
            session.note_first_media(first)
            clock.advance(40)
            session.finish_segment(first, returncode=1, reason="network_error")
            part1 = str(Path(directory) / "stream_part1.mp4")
            self.assertTrue(session.rename_segment(original, part1))
            part2 = str(Path(directory) / "stream_part2.mp4")
            failed = session.begin_segment(part2, reason="reconnect", attempt=2)
            clock.advance(10)
            session.finish_segment(failed, returncode=1, reason="offline")
            resumed = session.begin_segment(part2, reason="reconnect", attempt=3)
            clock.advance(10)
            session.note_first_media(resumed)
            self.assertEqual(session.segment_for_path(original)["segment_id"], first)
            self.assertEqual(session.segment_for_path(part1)["segment_id"], first)
            self.assertEqual(session.segment_for_path(part2)["segment_id"], resumed)
            self.assertEqual(len(session.snapshot()["segments"]), 3)
            self.assertFalse(Path(part1).exists())  # Metadata changes never rename media.
            self.assertEqual(load_session(session.journal_path)["segments"][0]["aliases"], [original, part1])

    def test_disk_failure_keeps_previous_snapshot_and_in_memory_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            session = self.make_session(directory)
            previous = Path(session.journal_path).read_bytes()
            with patch("lib.recording_session.os.replace", side_effect=OSError("disk full")):
                segment_id = session.begin_segment(Path(directory) / "stream.mp4")
            self.assertEqual(Path(session.journal_path).read_bytes(), previous)
            self.assertIn("disk full", session.last_error)
            self.assertEqual(session.data["segments"][0]["segment_id"], segment_id)
            self.assertEqual(list(Path(session.directory).glob("*.tmp")), [])
            self.assertTrue(session.save())
            self.assertIsNone(session.last_error)
            self.assertEqual(len(load_session(session.journal_path)["segments"]), 1)

    def test_unwritable_archive_does_not_abort_recording_state(self):
        with tempfile.TemporaryDirectory() as directory:
            obstacle = Path(directory) / "not_a_directory"
            obstacle.write_bytes(b"keep")
            session = RecordingSession("alice", "stream.mp4", directory=obstacle)
            segment_id = session.begin_segment("stream.mp4")
            session.note_first_media(segment_id)
            session.finish_segment(segment_id, returncode=0)
            session.finish()
            self.assertEqual(session.data["status"], "completed")
            self.assertIsNotNone(session.last_error)
            self.assertEqual(obstacle.read_bytes(), b"keep")

    def test_wall_clock_jump_is_evidence_not_a_rewritten_media_observation(self):
        with tempfile.TemporaryDirectory() as directory:
            clock = Clock()
            session = self.make_session(directory, clock)
            segment_id = session.begin_segment("stream.mp4")
            clock.advance(5)
            session.note_first_media(segment_id)
            media_wall = clock.wall
            clock.advance(15, wall_adjustment=-120)
            session.finish_segment(segment_id, returncode=0)
            data = load_session(session.journal_path)
            self.assertEqual(data["segments"][0]["first_media_wall_time"], media_wall)
            self.assertEqual(data["clock_events"][0]["offset_change_seconds"], -120.0)
            self.assertEqual(data["segments"][0]["ended_monotonic_time"] - data["segments"][0]["first_media_monotonic_time"], 15)

    def test_frozen_directory_is_persistent_beside_executable(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"STREAMCHATRECORDER_DATA_DIR": str(Path(directory))}):
                self.assertEqual(get_session_directory(), str(Path(directory) / "logs" / "recording_sessions"))

    def test_two_sessions_do_not_share_a_journal(self):
        with tempfile.TemporaryDirectory() as directory:
            first = self.make_session(directory)
            second = self.make_session(directory)
            self.assertNotEqual(first.journal_path, second.journal_path)
            self.assertNotEqual(first.data["session_id"], second.data["session_id"])
            self.assertEqual(len(list(Path(first.directory).glob("*.json"))), 2)

    def test_concurrent_media_notifications_record_only_first_observation(self):
        with tempfile.TemporaryDirectory() as directory:
            session = self.make_session(directory)
            segment_id = session.begin_segment("stream.mp4")
            threads = [threading.Thread(target=session.note_first_media, args=(segment_id, 1_700_000_010 + index, 110 + index)) for index in range(10)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=2)
                self.assertFalse(thread.is_alive())
            segment = load_session(session.journal_path)["segments"][0]
            self.assertIn(segment["first_media_monotonic_time"], range(110, 120))
            self.assertEqual(segment["first_media_wall_time"] - segment["first_media_monotonic_time"], 1_699_999_900)
            self.assertEqual(list(Path(session.directory).glob("*.tmp")), [])

    def test_finishing_session_records_unfinished_attempt_without_erasing_it(self):
        with tempfile.TemporaryDirectory() as directory:
            clock = Clock()
            session = self.make_session(directory, clock)
            session.begin_segment("stream.mp4")
            clock.advance(5)
            session.finish(status="failed")
            ended = session.data["ended_wall_time"]
            clock.advance(5)
            session.finish(status="failed")
            self.assertEqual(session.data["ended_wall_time"], ended)
            self.assertEqual(session.data["segments"][0]["status"], "interrupted")
            self.assertEqual(session.data["segments"][0]["end_reason"], "session_failed")

    def test_loader_rejects_future_schema_and_duplicate_segment_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            session = self.make_session(directory)
            session.begin_segment("stream.mp4")
            data = session.snapshot()
            data["schema_version"] = 999
            test_path = Path(directory) / "unsupported.json"
            test_path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ValueError):
                RecordingSession.load(test_path)
            data["schema_version"] = 1
            data["segments"].append(data["segments"][0])
            test_path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_session(test_path)

    def test_snapshot_is_a_detached_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            session = self.make_session(directory)
            segment_id = session.begin_segment("stream.mp4")
            session.snapshot()["segments"][0]["path"] = "changed"
            session.segment_for_path("stream.mp4")["aliases"].clear()
            self.assertEqual(session.data["segments"][0]["segment_id"], segment_id)
            self.assertTrue(session.data["segments"][0]["aliases"])


if __name__ == "__main__":
    unittest.main()
