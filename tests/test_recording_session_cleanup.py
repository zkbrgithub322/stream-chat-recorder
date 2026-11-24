"""Exercise session cleanup against disposable journals and media."""

import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from lib.recording_session import RecordingSession, open_session_lease, write_session_json
from lib.recording_session_cleanup import execute_session_cleanup, plan_session_cleanup
from lib.recording_sessions import list_sessions


class SessionCleanupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="vodrecovery-cleanup-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.directory = self.root / "logs" / "recording_sessions"
        self.archive = self.root / "logs" / "raw_chats"
        self.archive.mkdir(parents=True)
        self.trash = self.root / "simulated-trash"
        self.trash.mkdir()

    def make_session(self, *, status="completed", active=False, archived_chat=b'{"text":"hello"}\n'):
        session_id = uuid.uuid4().hex
        stem = f"alice - Live - 2026-11-21 18-00-00 [{session_id}]"
        media = self.root / f"{stem}.mp4"
        raw = self.root / f"{stem}_chat.raw.jsonl"
        backup = self.archive / f"{stem}_chat.raw.jsonl"
        media.write_bytes(b"original recording")
        raw.write_bytes(b'{"text":"hello"}\n')
        backup.write_bytes(archived_chat)
        session = RecordingSession("alice", media, raw_chat_path=raw, backup_chat_path=backup,
                                   directory=self.directory, session_id=session_id, claim_capture=active)
        segment = session.begin_segment(media)
        if active:
            self.addCleanup(session._capture_lease.close)
        else:
            session.finish_segment(segment, returncode=0)
            session.finish(status)
        return session, media, raw, backup

    def make_abandoned_session(self):
        session, media, raw, backup = self.make_session(active=True)
        session._capture_lease.close()
        return session, media, raw, backup

    def plan(self, selection=None, *, include_files=False, busy_ids=()):
        return plan_session_cleanup(selection, include_files=include_files,
                                    directory=self.directory, busy_ids=busy_ids)

    def recycle_fixture(self, name):
        path = Path(name)
        self.assertTrue(path.is_relative_to(self.root), name)
        self.assertFalse(path.is_relative_to(self.archive), name)
        path.rename(self.trash / path.name)
        return True

    def session_ids(self):
        return {row["session_id"] for row in list_sessions(self.directory)}

    def test_selected_and_all_history_only_leave_every_media_file(self):
        first, first_media, first_raw, first_backup = self.make_session()
        second, second_media, second_raw, second_backup = self.make_session()
        first_id, second_id = first.data["session_id"], second.data["session_id"]
        recovery = Path(first.journal_path).with_suffix(".recovery.json")
        write_session_json(recovery, {"session_id": first_id, "status": "recovered", "parts": []})
        combined = first_media.with_stem(first_media.stem + "_with_chat")
        combined.write_bytes(b"video with chat")

        first_plan = self.plan((first_id,))
        self.assertEqual([item.kind for item in first_plan.entries[0].files], ["recovery", "journal"])
        first_result = execute_session_cleanup(first_plan, self.recycle_fixture)
        self.assertEqual(first_result.removed_sessions, (first_id,))
        self.assertEqual(self.session_ids(), {second_id})
        self.assertFalse(recovery.exists())
        self.assertTrue(Path(first.journal_path).with_suffix(".lock").is_file())

        full_history = execute_session_cleanup(self.plan(), self.recycle_fixture)
        self.assertEqual(full_history.removed_sessions, (second_id,))
        self.assertEqual(self.session_ids(), set())
        for path in (first_media, first_raw, first_backup, second_media, second_raw, second_backup, combined):
            self.assertTrue(path.is_file(), path)

    def test_full_cleanup_only_recycles_confirmed_parts_and_working_chat_with_exact_backup(self):
        session, media, raw, backup = self.make_session()
        session_id = session.data["session_id"]
        part = media.with_stem(media.stem + "_part2")
        part_file = part.with_suffix(".mp4.part")
        part_file.write_bytes(b"a partly downloaded second video")
        segment = session.begin_segment(part)
        session.finish_segment(segment, returncode=1, reason="incomplete")
        combined = media.with_stem(media.stem + "_with_chat")
        combined.write_bytes(b"video with chat")
        partial_combined = part_file.with_name(f"{part_file.stem}_{session_id}_part_with_chat.mp4")
        partial_combined.write_bytes(b"recovered second video with chat")
        partial_chat = part_file.with_name(part_file.stem + "_chat.json")
        partial_chat.write_bytes(b"render input for the incomplete video")
        recovery = Path(session.journal_path).with_suffix(".recovery.json")
        write_session_json(recovery, {"session_id": session_id, "status": "recovered", "parts": [
            {"media_path": str(part_file), "output_path": str(partial_combined), "status": "success"},
        ]})
        chat_files = [media.with_name(media.stem + suffix)
                      for suffix in ("_chat.json", "_chat.mp4", "_chat_mask.mp4")]
        for chat in chat_files:
            chat.write_bytes(b"working chat file")
        unrelated = media.with_stem(media.stem + "_part3")
        unrelated.write_bytes(b"not registered")
        other, other_media, other_raw, _ = self.make_session(archived_chat=b'{"text":"other"}\n')

        plan = self.plan(include_files=True)
        self.assertEqual({entry.session_id for entry in plan.entries}, {session_id, other.data["session_id"]})
        original_backup = backup.read_bytes()
        result = execute_session_cleanup(plan, self.recycle_fixture)
        expected = {media, part_file, combined, partial_combined, raw, partial_chat, *chat_files,
                    recovery, Path(session.journal_path),
                    other_media, Path(other.journal_path)}
        self.assertEqual(set(map(Path, result.moved_files)), expected)
        self.assertEqual(result.skipped, ())
        self.assertEqual(self.session_ids(), set())
        self.assertEqual(backup.read_bytes(), original_backup)
        self.assertTrue(unrelated.is_file())
        self.assertTrue(other_raw.is_file(), "Equal-sized, different backup must preserve the working chat")

    def test_copy_outside_permanent_archive_does_not_make_working_chat_disposable(self):
        session, _, raw, backup = self.make_session()
        loose_backup = self.root / "loose-copy" / backup.name
        loose_backup.parent.mkdir()
        backup.rename(loose_backup)
        session.set_chat_paths(raw, loose_backup)

        plan = self.plan((session.data["session_id"],), include_files=True)
        result = execute_session_cleanup(plan, self.recycle_fixture)
        self.assertEqual(result.removed_sessions, (session.data["session_id"],))
        self.assertEqual(raw.read_bytes(), loose_backup.read_bytes())

    def test_capture_and_live_ownership_are_checked_at_preview_and_execution(self):
        running, running_media, _, _ = self.make_session(active=True)
        finished, finished_media, _, _ = self.make_session()
        running_id, finished_id = running.data["session_id"], finished.data["session_id"]
        plan = self.plan(include_files=True)
        self.assertEqual([entry.session_id for entry in plan.entries], [finished_id])
        self.assertEqual([session_id for session_id, _ in plan.skipped], [running_id])

        with open_session_lease(finished.journal_path):
            result = execute_session_cleanup(plan, self.recycle_fixture)
        self.assertEqual(result.moved_files, ())
        self.assertEqual({session_id for session_id, _ in result.skipped}, {running_id, finished_id})

        current_busy = execute_session_cleanup(self.plan((finished_id,)), self.recycle_fixture, busy_ids={finished_id})
        self.assertEqual(current_busy.moved_files, ())
        self.assertTrue(running_media.is_file())
        self.assertTrue(finished_media.is_file())
        self.assertEqual(self.session_ids(), {running_id, finished_id})

    def test_only_history_can_be_cleared_for_an_abandoned_capture(self):
        session, media, raw, backup = self.make_abandoned_session()
        session_id = session.data["session_id"]
        with patch("lib.recording_sessions._media_open", return_value=False):
            full = self.plan((session_id,), include_files=True)
            self.assertFalse(full.entries)
            self.assertEqual([skipped_id for skipped_id, _ in full.skipped], [session_id])

            plan = self.plan((session_id,))
            self.assertEqual([item.kind for item in plan.entries[0].files], ["journal"])
            with open_session_lease(session.journal_path):
                self.assertFalse(self.plan((session_id,)).entries)
                busy = execute_session_cleanup(plan, self.recycle_fixture)
            self.assertEqual(busy.moved_files, ())
            self.assertEqual([skipped_id for skipped_id, _ in busy.skipped], [session_id])

            result = execute_session_cleanup(plan, self.recycle_fixture)
        self.assertEqual(result.removed_sessions, (session_id,))
        self.assertEqual(result.moved_files, (session.journal_path,))
        self.assertEqual(self.session_ids(), set())
        for path in (media, raw, backup):
            self.assertTrue(path.is_file(), path)

    def test_abandoned_capture_requires_an_existing_lease_at_execution(self):
        session, media, _, _ = self.make_abandoned_session()
        session_id = session.data["session_id"]
        lock_path = Path(session.journal_path).with_suffix(".lock")
        with patch("lib.recording_sessions._media_open", return_value=False):
            plan = self.plan((session_id,))
            self.assertEqual(len(plan.entries), 1)
            lock_path.rename(self.root / "discarded.lock")

            result = execute_session_cleanup(plan, self.recycle_fixture)
            self.assertEqual(result.moved_files, ())
            self.assertFalse(lock_path.exists())
            self.assertFalse(self.plan((session_id,)).entries)
        self.assertTrue(Path(session.journal_path).is_file())
        self.assertTrue(media.is_file())

    def test_history_preserves_legacy_recording_and_abandoned_capture_with_open_part(self):
        legacy, _, _, _ = self.make_session(status="recording")
        session, media, _, _ = self.make_abandoned_session()
        legacy_id = legacy.data["session_id"]
        session_id = session.data["session_id"]
        with patch("lib.recording_sessions._media_open", return_value=False):
            self.assertFalse(self.plan((legacy_id,)).entries)
            plan = self.plan((session_id,))
            self.assertEqual(len(plan.entries), 1)

        part = media.with_suffix(".mp4.part")
        part.touch()
        with patch("lib.recording_sessions._media_open", side_effect=lambda path: Path(path) == part):
            self.assertFalse(self.plan((session_id,)).entries)
            result = execute_session_cleanup(plan, self.recycle_fixture)
        self.assertEqual(result.moved_files, ())
        self.assertTrue(part.is_file())
        self.assertEqual(self.session_ids(), {legacy_id, session_id})

    def test_changed_preview_is_rejected_before_any_move(self):
        session, media, _, _ = self.make_session()
        session_id = session.data["session_id"]
        plan = self.plan((session_id,), include_files=True)
        media.write_bytes(b"recording contents changed")
        result = execute_session_cleanup(plan, self.recycle_fixture)
        self.assertEqual(result.moved_files, ())
        self.assertEqual(result.removed_sessions, ())
        self.assertEqual([skipped_id for skipped_id, _ in result.skipped], [session_id])
        self.assertEqual(self.session_ids(), {session_id})

    def test_failed_media_move_keeps_journal_for_a_repeat_attempt(self):
        session, media, _, backup = self.make_session()
        session_id = session.data["session_id"]
        combined = media.with_stem(media.stem + "_with_chat")
        combined.write_bytes(b"video with chat")

        def fail_combined(path):
            if Path(path) == combined:
                return False
            return self.recycle_fixture(path)

        first = execute_session_cleanup(self.plan((session_id,), include_files=True), fail_combined)
        self.assertEqual(first.moved_files, (str(media),))
        self.assertEqual(first.removed_sessions, ())
        self.assertEqual(self.session_ids(), {session_id})
        self.assertTrue(combined.is_file())
        second = execute_session_cleanup(self.plan((session_id,), include_files=True), self.recycle_fixture)
        self.assertEqual(second.removed_sessions, (session_id,))
        self.assertFalse(combined.exists())
        self.assertTrue(backup.is_file())


if __name__ == "__main__":
    unittest.main()
