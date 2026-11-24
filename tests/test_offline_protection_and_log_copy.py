from contextlib import redirect_stdout
from functools import partial
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

import stream_chat_recorder
from lib import recording_runtime, recording_sessions
from lib.launcher_recording import RecordingState

try:
    from PySide6.QtCore import QObject, QPointF, Qt, QUrl, Slot
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None

if QApplication is not None:
    from lib import qt_launcher


class OfflineProtectionEngineTests(unittest.TestCase):
    def test_offline_without_wait_stops_on_first_attempt(self):
        attempts = []

        def fake_popen(cmd, **kwargs):
            attempts.append(list(cmd))
            mock_proc = MagicMock()
            mock_proc.stdout = io.StringIO("ERROR: [twitch:stream] sample: The channel is not currently live\n")
            mock_proc.poll.return_value = 1
            mock_proc.returncode = 1
            mock_proc.wait.return_value = 1
            return mock_proc

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            journals = root / "journals"
            output = io.StringIO()
            args = ["--record", "sample", "--skip-chat-gui", "--record-direct",
                    "--output-dir", str(root / "media")]
            with (
                patch.dict(os.environ, {"STREAMCHATRECORDER_RECORD_CHAT": "0"}),
                patch.object(recording_runtime, "RecordingRuntime",
                             side_effect=partial(recording_runtime.RecordingRuntime, directory=journals)),
                patch.object(stream_chat_recorder, "find_external_tool", side_effect=lambda tool: tool),
                patch.object(stream_chat_recorder, "get_configured_proxy", return_value=None),
                patch.object(stream_chat_recorder, "ffmpeg_accepts_dts_delta_threshold", return_value=False),
                patch("subprocess.Popen", side_effect=fake_popen),
                redirect_stdout(output),
            ):
                result = stream_chat_recorder.main_cli(args)

            self.assertEqual(result, 1)
            self.assertEqual([command[0] for command in attempts], ["yt-dlp"])
            state = RecordingState(session_id="test", directory=root, stage="checking")
            for line in output.getvalue().splitlines():
                state.consume(line)
            state.finish(result)
            self.assertTrue(state.ended_offline)
            self.assertEqual(state.presentation(), ("Офлайн", "Стрим сейчас не идёт"))

            row, = recording_sessions.list_sessions(journals)
            self.assertEqual(row["status"], "offline")
            self.assertEqual(row["state"], "offline")
            self.assertFalse(row["can_retry"])

    def test_recording_state_offline_finish_presentation(self):
        for code in (0, 1):
            with self.subTest(code=code):
                state = RecordingState(session_id="abc", directory=Path("."), stage="checking")
                state.consume("[LIFECYCLE] state=ended reason=offline has_media=0")
                state.finish(code)
                self.assertFalse(state.active)
                self.assertTrue(state.ended_offline)
                self.assertEqual(state.presentation(), ("Офлайн", "Стрим сейчас не идёт"))


@unittest.skipIf(QApplication is None, "PySide6 Essentials required")
class OfflineProtectionAndLogCopyUiTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication(["test"])
        self.temp_dir = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_dir.name)
        self.addCleanup(self.temp_dir.cleanup)
        self.enterContext(patch("lib.chat_position_gui.get_positions_config_path",
                                return_value=str(self.directory / "chat_positions.json")))
        self.enterContext(patch.object(qt_launcher, "get_default_priority", return_value="Normal"))

    def test_copy_to_clipboard_slot(self):
        with (
            patch.object(qt_launcher.channels, "ensure_dirs"),
            patch.object(qt_launcher.channels, "load_streamer_history", return_value=[]),
            patch.object(qt_launcher.channels, "get_cached_avatar_path", return_value=""),
            patch.object(qt_launcher, "get_default_directory", return_value=str(self.directory)),
            patch.object(qt_launcher, "load_gui_settings", return_value={}),
            patch.object(qt_launcher.windows_startup, "is_autostart_enabled", return_value=False),
        ):
            launcher = qt_launcher.Launcher(self.directory, auto_refresh=False)
            self.addCleanup(launcher._event_timer.stop)
            self.addCleanup(launcher._status_timer.stop)
            self.addCleanup(launcher._session_timer.stop)
            self.addCleanup(launcher._pool.shutdown)
            self.addCleanup(launcher._tray_pool.shutdown)

            self.assertFalse(launcher.copyToClipboard(""))
            self.assertTrue(launcher.copyToClipboard("Hello Log Text!"))
            clipboard = self.app.clipboard()
            self.assertEqual(clipboard.text(), "Hello Log Text!")

    def test_finish_recording_offline_emits_notice(self):
        with (
            patch.object(qt_launcher.channels, "ensure_dirs"),
            patch.object(qt_launcher.channels, "load_streamer_history", return_value=[{"login": "fixture_channel"}]),
            patch.object(qt_launcher.channels, "get_cached_avatar_path", return_value=""),
            patch.object(qt_launcher, "get_default_directory", return_value=str(self.directory)),
            patch.object(qt_launcher, "load_gui_settings", return_value={}),
            patch.object(qt_launcher.windows_startup, "is_autostart_enabled", return_value=False),
        ):
            launcher = qt_launcher.Launcher(self.directory, auto_refresh=False)
            self.addCleanup(launcher._event_timer.stop)
            self.addCleanup(launcher._status_timer.stop)
            self.addCleanup(launcher._session_timer.stop)
            self.addCleanup(launcher._pool.shutdown)
            self.addCleanup(launcher._tray_pool.shutdown)

            def row():
                return launcher.model.data(launcher.model.index(0, 0), qt_launcher.ChannelModel.Entry)

            state = RecordingState(session_id="test1", directory=self.directory, stage="checking")
            state.consume("[LIFECYCLE] state=ended reason=offline has_media=0")
            launcher._records["fixture_channel"] = state
            launcher._record_jobs["fixture_channel"] = state

            launcher._info["fixture_channel"] = {"is_live": True}
            launcher._finish_recording("fixture_channel", state, 1)
            self.assertIn("fixture_channel сейчас не в эфире", launcher.notice)
            self.assertIn("«Ждать»", launcher.notice)
            self.assertEqual(row()["badge"], "Офлайн")
            self.assertTrue(row()["isOffline"])

            launcher._apply_refresh({"fixture_channel": {"is_live": True, "viewers": 12}}, {}, "")
            self.assertEqual(row()["badge"], "В эфире")
            self.assertEqual(row()["stage"], "idle")
            self.assertTrue(row()["hasLog"])

            state = RecordingState(session_id="test2", directory=self.directory, stage="waiting", reason="offline")
            state.stop_requested = True
            launcher._record_jobs["fixture_channel"] = state
            with patch.object(launcher, "_notify") as notify:
                launcher._finish_recording("fixture_channel", state, 0)
            self.assertEqual(state.stage, "cancelled")
            notify.assert_not_called()

    def test_qml_offline_dialog_and_log_copy_ui(self):
        source = Path(__file__).resolve().parents[1]
        streamers = [{"login": "fixture_channel", "display_name": "fixture_channel", "last_recorded": ""}]
        start_calls = []

        class TestLauncher(qt_launcher.Launcher):
            @Slot(str, bool)
            def startRecording(self, login, wait):
                start_calls.append((login, wait))

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(qt_launcher.channels, "ensure_dirs"),
            patch.object(qt_launcher.channels, "get_history_file", return_value=str(Path(directory) / "streamers_history.json")),
            patch.object(qt_launcher.channels, "load_streamer_history", return_value=streamers),
            patch.object(qt_launcher.channels, "get_cached_avatar_path", return_value=str(Path(directory) / "avatar.png")),
            patch.object(qt_launcher, "get_default_directory", return_value=directory),
            patch.object(qt_launcher, "load_gui_settings", return_value={
                "record_chat": True, "live_notifications": True,
                "live_sound": True, "hide_to_tray": False,
            }),
            patch.object(qt_launcher, "save_gui_settings"),
            patch.object(qt_launcher.windows_startup, "is_autostart_enabled", return_value=False),
            patch.object(qt_launcher.recording_sessions, "list_sessions", return_value=[]),
        ):
            launcher = TestLauncher(source, auto_refresh=False)
            self.addCleanup(launcher._event_timer.stop)
            self.addCleanup(launcher._status_timer.stop)
            self.addCleanup(launcher._session_timer.stop)
            self.addCleanup(launcher._pool.shutdown)
            self.addCleanup(launcher._tray_pool.shutdown)

            engine = QQmlApplicationEngine()
            engine.rootContext().setContextProperty("backend", launcher)
            main_qml = source / "qml" / "Main.qml"
            engine.load(QUrl.fromLocalFile(str(main_qml)))
            self.assertEqual(len(engine.rootObjects()), 1)
            window = engine.rootObjects()[0]
            window.show()
            try:
                self.app.processEvents()
                dialog = window.findChild(QObject, "offlineRecordDialog")
                self.assertIsNotNone(dialog)
                card = window.findChild(QObject, "channelList").property("currentItem")
                button = card.findChild(QObject, "recordStreamButton")
                self.assertIsNotNone(button)
                point = button.mapToScene(QPointF(button.width() / 2, button.height() / 2)).toPoint()
                QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=point)
                self.assertFalse(dialog.property("visible"))
                self.assertEqual(start_calls, [("fixture_channel", False)])

                launcher._apply_refresh({"fixture_channel": {"is_live": False}}, {}, "")
                self.app.processEvents()
                point = button.mapToScene(QPointF(button.width() / 2, button.height() / 2)).toPoint()
                QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=point)
                self.assertTrue(dialog.property("visible"))

                # Test "Ждать эфир" button
                wait_btn = dialog.findChild(QObject, "waitForStreamButton")
                self.assertIsNotNone(wait_btn)
                wait_btn.click()
                self.assertEqual(start_calls, [("fixture_channel", False), ("fixture_channel", True)])

                # Test LogDialog "Копировать всё"
                log_dialog = window.findChild(object, "logDialog")
                self.assertIsNotNone(log_dialog)
                transcript = log_dialog.findChild(object, "logTranscript")
                self.assertIsNotNone(transcript)
                transcript.setProperty("text", "Sample log line 1\nSample log line 2")

                copy_btn = log_dialog.findChild(object, "copyAllButton")
                self.assertIsNotNone(copy_btn)
                self.assertFalse(copy_btn.property("copied"))
                self.assertFalse(copy_btn.property("success"))

                copy_btn.click()
                self.assertTrue(copy_btn.property("copied"))
                self.assertTrue(copy_btn.property("success"))
                self.assertIn("✓", copy_btn.property("text"))
                self.assertEqual(self.app.clipboard().text(), "Sample log line 1\nSample log line 2")
            finally:
                window.hide()
                self.app.processEvents()
                del engine
