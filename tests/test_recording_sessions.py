"""Session catalog and ownership tests using only isolated temporary files."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

from lib.recording_session import RecordingSession, SessionBusyError, load_session
from lib.recording_sessions import claim_session_processing, get_session, list_sessions


class SessionCatalogTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="vodrecovery-catalog-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.archive = self.root / "sessions"

    def make_session(self, name="recording.mp4", *, active=False, managed=False, session_id=None, created=100):
        media = self.root / name
        raw = self.root / (name + ".raw.jsonl")
        media.write_bytes(b"saved video fixture")
        raw.write_text('{"text":"saved chat"}\n', encoding="utf-8")
        session = RecordingSession("alice", media, raw_chat_path=raw, directory=self.archive,
                                   session_id=session_id, claim_capture=managed,
                                   clock=lambda: created, monotonic=lambda: 1)
        if managed:
            self.addCleanup(session.finish)
        segment_id = session.begin_segment(media)
        if not active:
            session.finish_segment(segment_id, returncode=0)
            session.finish()
        return session, media, raw

    def test_catalog_uses_uuids_and_lists_exact_parts_only(self):
        first, media, _ = self.make_session(created=100)
        second, another, _ = self.make_session("recording2.mp4", created=200)
        unrelated = self.root / "recording_part2.mp4"
        unrelated.write_bytes(b"not listed in this journal")
        (self.archive / "backup.json").write_text("{}", encoding="utf-8")
        rows = list_sessions(self.archive)
        self.assertEqual([row["session_id"] for row in rows], [second.data["session_id"], first.data["session_id"]])
        self.assertEqual([row["media_paths"] for row in rows], [[str(another)], [str(media)]])
        self.assertEqual(rows[1]["state"], "ready")
        self.assertTrue(rows[1]["can_retry"])
        detail = get_session(str(uuid.UUID(first.data["session_id"])), self.archive)
        self.assertEqual(detail["segments"][0]["media_path"], str(media))
        detail["segments"][0]["aliases"].clear()
        self.assertTrue(get_session(first.data["session_id"], self.archive)["segments"][0]["aliases"])

    def test_invalid_or_mismatched_journals_are_isolated(self):
        session, _, _ = self.make_session()
        wrong_id = uuid.uuid4().hex
        wrong_path = self.archive / (wrong_id + ".json")
        wrong_path.write_bytes(Path(session.journal_path).read_bytes())
        corrupt_id = uuid.uuid4().hex
        (self.archive / (corrupt_id + ".json")).write_text("{", encoding="utf-8")
        rows = {row["session_id"]: row for row in list_sessions(self.archive)}
        self.assertEqual(rows[session.data["session_id"]]["state"], "ready")
        for session_id in (wrong_id, corrupt_id):
            self.assertEqual(rows[session_id]["state"], "error")
            self.assertFalse(rows[session_id]["can_retry"])
            with self.assertRaises(ValueError):
                with claim_session_processing(session_id, self.archive):
                    self.fail("Invalid journal was claimed")
        with self.assertRaises(ValueError):
            get_session("../../elsewhere", self.archive)

    def test_active_capture_blocks_retry_in_another_process_and_copy(self):
        session, _, _ = self.make_session(active=True, managed=True, session_id=uuid.uuid4().hex)
        session_id = session.data["session_id"]
        self.assertEqual(get_session(session_id, self.archive)["state"], "active")
        script = (
            "import sys\n"
            "from lib.recording_sessions import claim_session_processing\n"
            "from lib.recording_session import SessionBusyError\n"
            "try:\n"
            "    with claim_session_processing(sys.argv[1], sys.argv[2]):\n"
            "        raise SystemExit(3)\n"
            "except SessionBusyError:\n"
            "    raise SystemExit(0)\n"
        )
        child = subprocess.run([sys.executable, "-c", script, session_id, str(self.archive)],
                               capture_output=True, text=True, timeout=10,
                               creationflags=0x08000000 if os.name == "nt" else 0)
        self.assertEqual(child.returncode, 0, child.stderr)
        copied = self.root / "copied.json"
        data = load_session(session.journal_path)
        data["status"] = "completed"
        copied.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(SessionBusyError):
            with claim_session_processing(copied, self.archive):
                self.fail("A copied journal bypassed active ownership")
        session.finish()
        previous = Path(session.journal_path).read_bytes()
        with self.assertRaises(FileExistsError):
            RecordingSession("alice", None, directory=self.archive, session_id=session_id, claim_capture=True)
        self.assertEqual(Path(session.journal_path).read_bytes(), previous)
        with claim_session_processing(copied, self.archive) as attempt:
            self.assertEqual(attempt.session_id, session_id)
            attempt.finish()

    def test_legacy_recording_ownership_is_unknown_and_blocks_retry(self):
        session, _, _ = self.make_session(active=True)
        row = get_session(session.data["session_id"], self.archive)
        self.assertEqual(row["state"], "active")
        self.assertFalse(row["can_retry"])
        with self.assertRaises(SessionBusyError):
            with claim_session_processing(session.data["session_id"], self.archive):
                self.fail("Ambiguous legacy recording was claimed")

    @unittest.skipUnless(os.name == "nt", "Windows media-handle check")
    def test_abandoned_capture_can_retry_after_media_handle_closes(self):
        session, media, _ = self.make_session(active=True, managed=True)
        session._capture_lease.close()  # Model a process exit before the terminal journal write.
        session_id = session.data["session_id"]
        with media.open("rb"):
            self.assertFalse(get_session(session_id, self.archive)["can_retry"])
            with self.assertRaises(SessionBusyError):
                with claim_session_processing(session_id, self.archive):
                    self.fail("Open orphan media was claimed")
        row = get_session(session_id, self.archive)
        self.assertEqual(row["state"], "error")
        self.assertTrue(row["can_retry"])
        with claim_session_processing(session_id, self.archive) as attempt:
            attempt.finish()

    def test_recovery_keeps_initial_journal_and_reports_per_part_outcomes(self):
        session, media, raw = self.make_session()
        session_id = session.data["session_id"]
        session.note_processing_result("error", [{"media_path": str(media), "status": "error", "error": "render failed"}])
        self.assertEqual(get_session(session_id, self.archive)["state"], "error")
        original_journal = Path(session.journal_path).read_bytes()
        original_chat = raw.read_bytes()
        with claim_session_processing(session_id, self.archive) as attempt:
            row = get_session(session_id, self.archive)
            self.assertEqual(row["state"], "retry")
            self.assertFalse(row["can_retry"])
            with self.assertRaises(SessionBusyError):
                with claim_session_processing(session_id, self.archive):
                    self.fail("Concurrent recovery was allowed")
            result = {"media_path": str(media), "output_path": str(self.root / "recording_with_chat.mp4"), "status": "success"}
            attempt.finish("recovered", [result])
        detail = get_session(session_id, self.archive)
        self.assertEqual(detail["state"], "recovered")
        self.assertEqual(detail["segments"][0]["recovery"], result)
        self.assertEqual(Path(session.journal_path).read_bytes(), original_journal)
        self.assertEqual(raw.read_bytes(), original_chat)

    def test_processing_failure_is_saved_and_releases_the_lease(self):
        session, _, _ = self.make_session()
        session_id = session.data["session_id"]
        with self.assertRaisesRegex(RuntimeError, "test render failure"):
            with claim_session_processing(session_id, self.archive):
                raise RuntimeError("test render failure")
        detail = get_session(session_id, self.archive)
        self.assertTrue(detail["can_retry"])
        self.assertEqual(detail["recovery"]["error"], "test render failure")
        with claim_session_processing(session_id, self.archive) as attempt:
            attempt.finish()

    def test_distinct_sessions_with_same_exact_media_are_ambiguous(self):
        first, _, _ = self.make_session()
        second, _, _ = self.make_session("recording.mkv")
        self.assertTrue(get_session(second.data["session_id"], self.archive)["can_retry"])
        third, _, _ = self.make_session()
        for session in (first, third):
            row = get_session(session.data["session_id"], self.archive)
            self.assertEqual(row["state"], "error")
            self.assertFalse(row["can_retry"])
            with self.assertRaisesRegex(ValueError, "нескольких"):
                with claim_session_processing(session.data["session_id"], self.archive):
                    self.fail("Shared source media was claimed")

    def test_recovery_destinations_do_not_collide_across_media_extensions(self):
        first, first_media, _ = self.make_session()
        second, second_media, _ = self.make_session("recording.mkv")
        with claim_session_processing(first.data["session_id"], self.archive) as attempt:
            first_output = attempt.output_paths[str(first_media)]
            attempt.finish()
        with claim_session_processing(second.data["session_id"], self.archive) as attempt:
            second_output = attempt.output_paths[str(second_media)]
            attempt.finish()
        self.assertNotEqual(first_output, second_output)
        self.assertIn(first.data["session_id"], first_output)
        self.assertIn(second.data["session_id"], second_output)

    def test_shared_raw_archive_between_legacy_sessions_is_ambiguous(self):
        first, _, raw = self.make_session()
        second, _, _ = self.make_session("another.mp4")
        second.set_chat_paths(raw)
        for session in (first, second):
            row = get_session(session.data["session_id"], self.archive)
            self.assertEqual(row["state"], "error")
            self.assertFalse(row["can_retry"])
            self.assertIn("нескольких журналах", row["block_reason"])

    def test_completed_video_without_chat_has_a_separate_state(self):
        session, _, _ = self.make_session()
        session.set_chat_paths()
        row = get_session(session.data["session_id"], self.archive)
        self.assertEqual(row["state"], "video_only")
        self.assertFalse(row["can_retry"])

    def test_partial_alias_and_metadata_rejection(self):
        session, media, _ = self.make_session()
        partial = media.with_suffix(".ts.part")
        media.rename(partial)
        with claim_session_processing(session.data["session_id"], self.archive) as attempt:
            self.assertEqual(attempt.media_paths, [str(partial)])
            attempt.finish()
        partial.rename(media.with_suffix(".ytdl"))
        row = get_session(session.data["session_id"], self.archive)
        self.assertEqual(row["media_paths"], [])
        self.assertFalse(row["can_retry"])


if __name__ == "__main__":
    unittest.main()
