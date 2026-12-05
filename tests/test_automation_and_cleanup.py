"""Regression tests for v1.1.0 automation, cleanup, notifications, and chat confirmations."""

from contextlib import ExitStack
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

import stream_chat_recorder as core
import stream_chat_recorder_gui as gui_entry
from lib import recording_sessions, twitch_user_service
from lib.chat_position_gui import is_streamer_chat_enabled, set_streamer_chat_enabled
from lib.launcher_recording import RecordingState
from lib.recording_session import RecordingSession
from lib.recording_session_cleanup import execute_session_cleanup, plan_session_cleanup
from lib.session_recovery_gui import present_session

try:
    from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPointF, Qt, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from lib import qt_launcher
except ModuleNotFoundError as error:
    if error.name != "PySide6":
        raise
    QApplication = None


def _probe_json(has_video=True, has_audio=True, duration=120.0, returncode=0):
    streams = []
    if has_video:
        streams.append({"codec_type": "video", "duration": str(duration)})
    if has_audio:
        streams.append({"codec_type": "audio", "duration": str(duration)})
    payload = json.dumps({"streams": streams, "format": {"duration": str(duration)}}).encode("utf-8")
    return SimpleNamespace(returncode=returncode, stdout=payload, stderr=b"")


def _wait_until(predicate, timeout_ms=2000):
    deadline = time.monotonic() + timeout_ms / 1000.0
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        QTest.qWait(20)
    return True


class SourceDeletionAndArtifactCleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="scr-v110-core-")
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.data_root = self.root / "appdata"
        self.out_dir = self.root / "downloads"
        self.raw_archive = self.data_root / "logs" / "raw_chats"
        self.raw_archive.mkdir(parents=True)
        self.out_dir.mkdir(parents=True)
        self.env_patch = patch.dict(os.environ, {
            "STREAMCHATRECORDER_DATA_DIR": str(self.data_root),
            "STREAMCHATRECORDER_DOWNLOAD_DIR": str(self.out_dir),
        })
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    def _make_recorder(self, stem, *, working_chat=True, backup_chat=True):
        working = self.out_dir / f"{stem}_chat.raw.jsonl"
        backup = self.raw_archive / f"{stem}_chat.raw.jsonl"
        payload = '{"command":"PRIVMSG","tags":{"tmi-sent-ts":"1700000010000"},"text":"hello"}\n'
        if working_chat:
            working.write_text(payload, encoding="utf-8")
        if backup_chat:
            backup.write_text(payload, encoding="utf-8")
        return SimpleNamespace(
            raw_log_path=str(working),
            backup_raw_log_path=str(backup) if backup_chat else None,
            messages_count=1,
            start_wall_time=1700000000.0,
        ), working, backup

    def _run_chat_processing(self, video_file, recorder, *, delete_source=False, cleanup_artifacts=False,
                             composite_ok=True, composite_probe=None, write_chat_mp4=True,
                             session=None, comments_count=1):
        base = str(video_file.with_suffix(""))
        comp_path = Path(f"{base}_with_chat.mp4")

        def fake_check_output(cmd, *args, **kwargs):
            text = " ".join(str(x) for x in cmd)
            if "stream=width,height,duration" in text:
                return b"1920,1080,120.0\n"
            return b"120.0\n"

        def fake_convert(raw_log, json_path, **kwargs):
            comments = [{"_id": str(i)} for i in range(comments_count)]
            Path(json_path).write_text(json.dumps({"comments": comments}), encoding="utf-8")
            return json_path

        def fake_render(converted_json, chat_mp4, **kwargs):
            if write_chat_mp4:
                Path(chat_mp4).write_bytes(b"rendered chat")
                Path(f"{base}_chat_mask.mp4").write_bytes(b"mask")
                return True
            return False

        def fake_composite(src, chat_mp4, dst, **kwargs):
            if composite_ok:
                Path(dst).write_bytes(b"C" * 2048)
                return True
            return False

        def fake_run(cmd, *args, **kwargs):
            target = os.path.normcase(os.path.realpath(str(cmd[-1])))
            if target == os.path.normcase(os.path.realpath(str(comp_path))):
                return composite_probe or _probe_json(True, True, 120.0)
            return _probe_json(True, True, 120.0)

        with (
            patch.object(core, "_prepare_tools"),
            patch.object(core, "get_twitch_user_info", return_value=(12345, "Streamer")),
            patch.object(core, "load_chat_position", return_value={}),
            patch.object(core, "get_ffmpeg_path", return_value="ffmpeg"),
            patch.object(core, "get_ffprobe_path", return_value="ffprobe"),
            patch.object(core.subprocess, "check_output", side_effect=fake_check_output),
            patch.object(core.subprocess, "run", side_effect=fake_run),
            patch.object(core, "convert_raw_chat_to_td_json", side_effect=fake_convert),
            patch.object(core, "render_chat_video", side_effect=fake_render),
            patch.object(core, "composite_chat_onto_video", side_effect=fake_composite),
        ):
            parts = core.process_chat_for_recording(
                [str(video_file)],
                "alice",
                recorder,
                recording_session=session,
                delete_source_after_chat=delete_source,
                cleanup_recording_artifacts=cleanup_artifacts,
            )
        return parts, comp_path

    def test_delete_source_after_verified_composite_and_session_catalog(self):
        session_id = uuid.uuid4().hex
        stem = f"alice - Live - 2026-12-02 10-00-00 [{session_id}]"
        video = self.out_dir / f"{stem}.mp4"
        video.write_bytes(b"V" * 4096)
        recorder, working, backup = self._make_recorder(stem)
        session = RecordingSession("alice", video, raw_chat_path=working, backup_chat_path=backup,
                                   directory=self.data_root / "logs" / "recording_sessions",
                                   session_id=session_id)
        seg_id = session.begin_segment(video)
        session.finish_segment(seg_id, returncode=0)

        parts, comp_path = self._run_chat_processing(
            video, recorder, delete_source=True, cleanup_artifacts=True, session=session,
        )
        session.finish("completed")

        self.assertFalse(video.exists())
        self.assertTrue(comp_path.is_file())
        self.assertTrue(parts[0]["source_deleted"])

        rows = recording_sessions.list_sessions(self.data_root / "logs" / "recording_sessions")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["state"], "completed")
        self.assertFalse(row["can_retry"])
        self.assertIn("удалено", row["block_reason"])
        presented = present_session(row)
        self.assertTrue(presented["canOpen"])
        self.assertEqual(presented["output_path"], str(comp_path))
        self.assertIn("исходник удалён", presented["details"])

        # Recycling with files still removes _with_chat.mp4 while sparing logs/raw_chats backup.
        trash = self.root / "trash"
        trash.mkdir()
        plan = plan_session_cleanup((session_id,), include_files=True,
                                    directory=self.data_root / "logs" / "recording_sessions")
        result = execute_session_cleanup(plan, lambda p: Path(p).rename(trash / Path(p).name) or True)
        self.assertEqual(result.removed_sessions, (session_id,))
        self.assertFalse(comp_path.exists())
        self.assertTrue(backup.is_file())

    def test_delete_source_aborts_on_failed_probe_no_comments_or_render_failure(self):
        for name, kwargs in (
            ("missing_audio", {"composite_probe": _probe_json(True, False, 120.0)}),
            ("truncated", {"composite_probe": _probe_json(True, True, 40.0)}),
            ("probe_error", {"composite_probe": _probe_json(True, True, 120.0, returncode=1)}),
            ("composite_failed", {"composite_ok": False}),
            ("render_failed", {"write_chat_mp4": False}),
            ("no_comments", {"comments_count": 0}),
        ):
            with self.subTest(name=name):
                stem = f"alice - Live - {name}"
                video = self.out_dir / f"{stem}.mp4"
                video.write_bytes(b"V" * 4096)
                recorder, _, _ = self._make_recorder(stem)
                parts, _ = self._run_chat_processing(video, recorder, delete_source=True, **kwargs)
                self.assertTrue(video.is_file())
                self.assertFalse(parts[0].get("source_deleted"))

    def test_cleanup_recording_artifacts_cleans_output_dir_without_touching_raw_archive(self):
        stem = f"alice - Live - 2026-12-02 11-00-00 [{uuid.uuid4().hex}]"
        video = self.out_dir / f"{stem}.mp4"
        video.write_bytes(b"V" * 4096)
        ytdl = self.out_dir / f"{stem}.mp4.ytdl"
        part = self.out_dir / f"{stem}.mp4.part"
        frag = self.out_dir / f"{stem}.mp4.part-Frag3"
        for leftover in (ytdl, part, frag):
            leftover.write_bytes(b"leftover")

        unfinalized_stem = self.out_dir / f"{stem}_part2"
        unfinalized_part = Path(f"{unfinalized_stem}.mp4.part")
        unfinalized_part.write_bytes(b"sole media part")

        recorder, working, backup = self._make_recorder(stem)
        backup_bytes = backup.read_bytes()

        self._run_chat_processing(video, recorder, delete_source=False, cleanup_artifacts=True)
        core._cleanup_session_output_artifacts(
            str(video), 2, [str(video)], recorder, session_has_media=True,
        )

        self.assertFalse((self.out_dir / "chat_render.log").exists())
        self.assertTrue((self.data_root / "logs" / "chat_render.log").is_file())
        self.assertFalse(working.exists())
        self.assertTrue(backup.is_file())
        self.assertEqual(backup.read_bytes(), backup_bytes)
        self.assertFalse(ytdl.exists())
        self.assertFalse(part.exists())
        self.assertFalse(frag.exists())
        # Unfinalized sole part without .mp4 must never be deleted.
        self.assertTrue(unfinalized_part.is_file())

    def test_cleanup_keeps_working_raw_chat_when_backup_is_incomplete(self):
        stem = "alice - Live - backup-smaller"
        video = self.out_dir / f"{stem}.mp4"
        video.write_bytes(b"V" * 4096)
        recorder, working, backup = self._make_recorder(stem)
        working.write_text('{"msg":1}\n{"msg":2}\n', encoding="utf-8")
        backup.write_text('{"msg":1}\n', encoding="utf-8")

        core._cleanup_session_output_artifacts(str(video), 1, [str(video)], recorder, session_has_media=True)
        self.assertTrue(working.is_file())


@unittest.skipIf(QApplication is None, "PySide6 Essentials required")
class LauncherAutomationNotificationsAndConfirmTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        os.environ.setdefault("QT_QUICK_BACKEND", "software")
        cls.app = QApplication.instance() or QApplication(["SCR v1.1.0 tests"])

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="scr-v110-gui-")))
        self.data_dir = self.root / "profile"
        self.out_dir = self.root / "downloads"
        self.data_dir.mkdir()
        self.out_dir.mkdir()
        self.stack.enter_context(patch.dict(os.environ, {
            "STREAMCHATRECORDER_DATA_DIR": str(self.data_dir),
            "STREAMCHATRECORDER_DOWNLOAD_DIR": str(self.out_dir),
        }))
        self.history_file = self.data_dir / "config" / "streamers_history.json"
        self.history_file.parent.mkdir(parents=True)
        self.history_file.write_text(
            json.dumps([
                {"login": "alice", "display_name": "Alice", "last_recorded": "", "auto_record": False},
                {"login": "bob", "display_name": "Bob", "last_recorded": "", "auto_record": True},
            ]),
            encoding="utf-8",
        )
        self.gui_settings_file = self.data_dir / "config" / "gui_settings.json"
        self.positions_file = self.data_dir / "config" / "chat_positions.json"
        self.positions_file.write_text("{}", encoding="utf-8")
        self.stack.enter_context(patch.object(qt_launcher.channels, "get_history_file", return_value=str(self.history_file)))
        self.stack.enter_context(patch.object(qt_launcher.channels, "get_cached_avatar_path", return_value=str(self.root / "none.png")))
        self.stack.enter_context(patch.object(qt_launcher.windows_startup, "is_autostart_enabled", return_value=False))
        self.stack.enter_context(patch.object(gui_entry, "get_gui_config_path", return_value=str(self.gui_settings_file)))
        self.stack.enter_context(patch("lib.chat_position_gui.get_positions_config_path", return_value=str(self.positions_file)))
        self.stack.enter_context(patch.object(qt_launcher, "automatic_tools_enabled", return_value=True))
        self.stack.enter_context(patch.object(qt_launcher, "find_external_tool", return_value="tool.exe"))
        self.stack.enter_context(patch.object(qt_launcher, "WindowsTray"))
        self.stack.enter_context(
            patch.object(
                qt_launcher.Launcher,
                "_spawn",
                side_effect=AssertionError("unexpected subprocess spawn in GUI unit test"),
            )
        )

    def _make_launcher(self):
        launcher = qt_launcher.Launcher(Path(__file__).resolve().parents[1], auto_refresh=False)
        self.addCleanup(launcher._event_timer.stop)
        self.addCleanup(launcher._status_timer.stop)
        self.addCleanup(launcher._session_timer.stop)
        self.addCleanup(launcher._pool.shutdown)
        self.addCleanup(launcher._tray_pool.shutdown)
        return launcher

    def test_auto_record_starts_and_respects_manual_stop_until_offline_or_new_stream(self):
        launcher = self._make_launcher()
        launcher.setPreference("delete_source_after_chat", True)
        launcher.setPreference("cleanup_recording_artifacts", True)

        with patch.object(launcher, "_spawn") as spawn:
            # First poll: bob goes live with auto_record=True while tools were still "checking" (tray startup).
            launcher._apply_refresh(
                {
                    "alice": {"login": "alice", "is_live": True, "stream_id": "a1"},
                    "bob": {"login": "bob", "is_live": True, "stream_id": "b1", "title": "Live now"},
                },
                {},
                "",
            )
            spawn.assert_called_once()
            cmd = spawn.call_args.args[0]
            self.assertIn("--delete-source-after-chat", cmd)
            self.assertIn("--cleanup-recording-artifacts", cmd)
            self.assertIn("bob", cmd)

            # Manual stop suppresses auto-record on same stream_id b1 even across repeated live polls.
            state = launcher._record_jobs["bob"]
            with patch.object(tempfile, "gettempdir", return_value=str(self.root)):
                launcher.stopRecording("bob")
            launcher._finish_recording("bob", state, 0)
            spawn.reset_mock()

            launcher._apply_refresh(
                {"bob": {"login": "bob", "is_live": True, "stream_id": "b1"}},
                {},
                "",
            )
            spawn.assert_not_called()

            # New broadcast id re-arms immediately even without an intermediate offline poll.
            launcher._apply_refresh(
                {"bob": {"login": "bob", "is_live": True, "stream_id": "b2"}},
                {},
                "",
            )
            spawn.assert_called_once()
            state2 = launcher._record_jobs["bob"]
            launcher._update_recording("bob", state2, ["[LIFECYCLE] state=recording reason=downloading has_media=1"])
            launcher._finish_recording("bob", state2, 0)
            spawn.reset_mock()

            # Normal finish sets stale-GQL suppression for the same stream_id until offline transition.
            launcher._apply_refresh(
                {"bob": {"login": "bob", "is_live": True, "stream_id": "b2"}},
                {},
                "",
            )
            spawn.assert_not_called()

            launcher._apply_refresh({"bob": {"login": "bob", "is_live": False}}, {}, "")
            launcher._apply_refresh(
                {"bob": {"login": "bob", "is_live": True, "stream_id": "b3"}},
                {},
                "",
            )
            spawn.assert_called_once()

            # Persisted per-channel auto_record toggle
            spawn.reset_mock()
            self.assertTrue(twitch_user_service.is_streamer_auto_record("bob"))
            launcher.toggleChannelAutoRecord("alice")
            self.assertTrue(twitch_user_service.is_streamer_auto_record("alice"))
            spawn.assert_called_once()
            self.assertIn("alice", spawn.call_args.args[0])

    def test_process_notifications_routing_and_sound_policy(self):
        launcher = self._make_launcher()
        self.assertTrue(launcher.settings["process_notifications"])
        events = []

        def fake_send(title, message, *, test=False, category="live", sound=None):
            events.append((title, message, category, sound))

        with patch.object(launcher, "_send_notification", side_effect=fake_send):
            state = RecordingState("1" * 32, self.out_dir, "waiting", started_from_wait=True)
            launcher._records["alice"] = state
            launcher._record_jobs["alice"] = state
            launcher._update_recording("alice", state, ["[LIFECYCLE] state=recording reason=downloading has_media=1"])
            launcher._update_recording("alice", state, ["[1/2] 10%"])
            state.saved_file = str(self.out_dir / "alice_with_chat.mp4")
            launcher._finish_recording("alice", state, 0)

            self.assertEqual(len(events), 3)
            self.assertEqual(events[0][2:], ("process", False))
            self.assertEqual(events[1][2:], ("process", False))
            self.assertEqual(events[2][2:], ("process", True))
            self.assertEqual(events[2][1], "alice_with_chat.mp4")

        # Verify real _send_notification respects sound=False silently and respects process_notifications=False
        launcher._settings["live_sound"] = True
        launcher._settings["live_notifications"] = False
        with patch.object(launcher._tray, "notify", return_value=True) as tray_notify, \
             patch("winsound.PlaySound", create=True) as beep:
            launcher._send_notification("t1", "m1", category="process", sound=False)
            launcher._tray_pool.submit(lambda: None).result(timeout=3)
            tray_notify.assert_called_once_with("t1", "m1")
            beep.assert_not_called()

            tray_notify.reset_mock()
            launcher._send_notification("t2", "m2", category="process", sound=True)
            launcher._tray_pool.submit(lambda: None).result(timeout=3)
            tray_notify.assert_called_once_with("t2", "m2")
            beep.assert_called_once()

            tray_notify.reset_mock()
            beep.reset_mock()
            launcher.setPreference("process_notifications", False)
            launcher._send_notification("t3", "m3", category="process", sound=True)
            launcher._tray_pool.submit(lambda: None).result(timeout=3)
            tray_notify.assert_not_called()
            beep.assert_not_called()

    def test_qml_chat_disable_confirmation_and_auto_record_badge(self):
        launcher = self._make_launcher()
        source = Path(__file__).resolve().parents[1]
        engine = QQmlApplicationEngine()
        warnings = []
        engine.warnings.connect(lambda entries: warnings.extend(item.toString() for item in entries))
        engine.rootContext().setContextProperty("backend", launcher)
        engine.load(QUrl.fromLocalFile(str(source / "qml" / "Main.qml")))
        self.assertTrue(engine.rootObjects(), warnings)
        window = engine.rootObjects()[0]
        window.show()
        try:
            self.app.processEvents()
            dialog = window.findChild(QObject, "disableChatDialog")
            toggle = window.findChild(QObject, "recordChatToggle")
            self.assertIsNotNone(dialog)
            self.assertIsNotNone(toggle)
            self.assertTrue(toggle.property("checked"))

            # Unchecking recordChatToggle opens confirmation dialog; cancel keeps chat enabled.
            pos = toggle.mapToScene(QPointF(toggle.width() / 2, toggle.height() / 2)).toPoint()
            QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=pos)
            self.assertTrue(_wait_until(lambda: dialog.property("opened")))
            self.assertTrue(launcher.settings["record_chat"])
            cancel_btn = dialog.findChild(QObject, "confirmationCancelButton")
            QTest.mouseClick(window, Qt.MouseButton.LeftButton,
                             pos=cancel_btn.mapToScene(QPointF(cancel_btn.width() / 2, cancel_btn.height() / 2)).toPoint())
            self.assertTrue(_wait_until(lambda: not dialog.property("visible")))
            self.assertTrue(launcher.settings["record_chat"])
            self.assertTrue(toggle.property("checked"))

            # Uncheck again and confirm -> record_chat becomes False.
            QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=pos)
            self.assertTrue(_wait_until(lambda: dialog.property("opened")))
            accept_btn = dialog.findChild(QObject, "confirmationAcceptButton")
            QTest.mouseClick(window, Qt.MouseButton.LeftButton,
                             pos=accept_btn.mapToScene(QPointF(accept_btn.width() / 2, accept_btn.height() / 2)).toPoint())
            self.assertTrue(_wait_until(lambda: not dialog.property("visible")))
            self.assertFalse(launcher.settings["record_chat"])
            self.assertFalse(toggle.property("checked"))

            # Re-checking works immediately without opening confirmation dialog.
            QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=pos)
            self.app.processEvents()
            self.assertFalse(dialog.property("visible"))
            self.assertTrue(launcher.settings["record_chat"])

            # Verify ChannelCard shows autoRecordBadge for bob and hides for alice; verify per-channel confirm.
            channel_list = window.findChild(QObject, "channelList")
            cards = [item for item in channel_list.property("contentItem").childItems()
                     if item.objectName() == "channelCard"]
            bob_card = next(c for c in cards if c.property("entry")["login"] == "bob")
            alice_card = next(c for c in cards if c.property("entry")["login"] == "alice")
            self.assertTrue(bob_card.findChild(QObject, "autoRecordBadge").isVisible())
            self.assertFalse(alice_card.findChild(QObject, "autoRecordBadge").isVisible())

            chat_item = alice_card.findChild(QObject, "chatToggleMenuItem")
            self.assertIsNotNone(chat_item)
            chat_item.triggered.emit()
            self.assertTrue(_wait_until(lambda: dialog.property("opened")))
            accept_btn = dialog.findChild(QObject, "confirmationAcceptButton")
            QTest.mouseClick(window, Qt.MouseButton.LeftButton,
                             pos=accept_btn.mapToScene(QPointF(accept_btn.width() / 2, accept_btn.height() / 2)).toPoint())
            self.assertTrue(_wait_until(lambda: not dialog.property("visible")))
            self.assertFalse(is_streamer_chat_enabled("alice"))

            # Re-enabling channel chat does NOT show confirmation dialog.
            chat_item.triggered.emit()
            self.app.processEvents()
            self.assertFalse(dialog.property("visible"))
            self.assertTrue(is_streamer_chat_enabled("alice"))
            self.assertFalse(warnings, warnings)
        finally:
            window.hide()
            self.app.processEvents()
            del engine


if __name__ == "__main__":
    unittest.main()
