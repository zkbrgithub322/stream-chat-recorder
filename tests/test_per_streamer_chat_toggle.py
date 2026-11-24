"""Tests for per-streamer chat recording enable/disable feature."""

import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from lib import chat_position_gui as pos_gui
import stream_chat_recorder


class PerStreamerChatToggleTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.positions_path = Path(self.temp_dir.name) / "chat_positions.json"
        self.positions_path.write_text("{}", encoding="utf-8")
        self.patcher = patch.object(pos_gui, "get_positions_config_path", return_value=str(self.positions_path))
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.temp_dir.cleanup()

    def test_default_is_enabled(self):
        self.assertTrue(pos_gui.is_streamer_chat_enabled("unknown_streamer"))
        self.assertTrue(stream_chat_recorder.is_chat_recording_enabled("unknown_streamer"))

    def test_set_and_query_streamer_chat_enabled(self):
        # Disable chat for streamer1
        result = pos_gui.set_streamer_chat_enabled("streamer1", False)
        self.assertFalse(result)
        self.assertFalse(pos_gui.is_streamer_chat_enabled("streamer1"))
        self.assertFalse(stream_chat_recorder.is_chat_recording_enabled("streamer1"))

        # Other streamer still enabled
        self.assertTrue(pos_gui.is_streamer_chat_enabled("other_streamer"))
        self.assertTrue(stream_chat_recorder.is_chat_recording_enabled("other_streamer"))

        # Re-enable chat for streamer1
        result2 = pos_gui.set_streamer_chat_enabled("streamer1", True)
        self.assertTrue(result2)
        self.assertTrue(pos_gui.is_streamer_chat_enabled("streamer1"))
        self.assertTrue(stream_chat_recorder.is_chat_recording_enabled("streamer1"))

    def test_streamer_chat_toggle_preserves_existing_layout(self):
        # Create an existing profile with custom coordinates
        pos_gui.save_chat_position("streamer2", {"x": 120, "y": 240, "opacity": 50, "priority": "High"})
        # Disable chat
        pos_gui.set_streamer_chat_enabled("streamer2", False)

        loaded = pos_gui.load_chat_position("streamer2")
        self.assertEqual(loaded["x"], 120)
        self.assertEqual(loaded["y"], 240)
        self.assertEqual(loaded["opacity"], 50)
        self.assertEqual(loaded["priority"], "High")
        self.assertFalse(loaded["record_chat"])

    def test_chat_override_preserves_geometry_from_default_profile(self):
        pos_gui.save_chat_position("default", {"x": 275, "record_chat": False})
        self.assertFalse(pos_gui.is_streamer_chat_enabled("streamer2"))
        self.assertTrue(pos_gui.toggle_streamer_chat_enabled("streamer2"))
        loaded = pos_gui.load_chat_position("streamer2")
        self.assertEqual(loaded["x"], 275)
        self.assertTrue(loaded["record_chat"])
        self.assertFalse(pos_gui.is_streamer_chat_enabled("other_streamer"))

    def test_unreadable_profiles_leave_chat_disabled_without_overwriting_config(self):
        self.positions_path.write_text("{broken", encoding="utf-8")
        self.assertFalse(pos_gui.is_streamer_chat_enabled("streamer1"))
        self.assertFalse(stream_chat_recorder.is_chat_recording_enabled("streamer1"))
        with self.assertRaises(ValueError):
            pos_gui.toggle_streamer_chat_enabled("streamer1")
        self.assertEqual(self.positions_path.read_text(encoding="utf-8"), "{broken")

    def test_env_var_override_takes_precedence(self):
        # When env var is explicitly "0", chat is disabled even if streamer is enabled
        with patch.dict(os.environ, {"STREAMCHATRECORDER_RECORD_CHAT": "0"}):
            self.assertFalse(stream_chat_recorder.is_chat_recording_enabled("streamer1"))

        # When env var is explicitly "1", chat is enabled even if streamer setting is false
        pos_gui.set_streamer_chat_enabled("streamer1", False)
        with patch.dict(os.environ, {"STREAMCHATRECORDER_RECORD_CHAT": "1"}):
            self.assertTrue(stream_chat_recorder.is_chat_recording_enabled("streamer1"))

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 required for QtLauncher tests")
    def test_qt_launcher_toggle_and_start_recording(self):
        from PySide6.QtCore import QLockFile
        from PySide6.QtWidgets import QApplication
        from lib import qt_launcher

        app = QApplication.instance() or QApplication([sys.argv[0]])
        with patch("lib.qt_launcher.WindowsTray"), \
             patch.object(qt_launcher.channels, "ensure_dirs"), \
             patch.object(qt_launcher.channels, "load_streamer_history", return_value=[{"login": "streamer1", "display_name": "Streamer1"}]), \
             patch.object(qt_launcher.channels, "get_cached_avatar_path", return_value=""), \
             patch.object(qt_launcher, "load_gui_settings", return_value={"record_chat": True, "direct_recording": False}), \
             patch.object(qt_launcher, "get_default_directory", return_value=self.temp_dir.name), \
             patch.object(qt_launcher.windows_startup, "is_autostart_enabled", return_value=False):
            launcher = qt_launcher.Launcher(Path(self.temp_dir.name), auto_refresh=False)
            self.addCleanup(launcher._event_timer.stop)
            self.addCleanup(launcher._status_timer.stop)
            self.addCleanup(launcher._session_timer.stop)
            self.addCleanup(launcher._pool.shutdown)
            self.addCleanup(launcher._tray_pool.shutdown)

            self.assertTrue(pos_gui.is_streamer_chat_enabled("streamer1"))

            # Toggle chat off
            with patch.object(launcher, "_notify") as mock_notify:
                launcher.toggleChannelChat("streamer1")
                self.assertFalse(pos_gui.is_streamer_chat_enabled("streamer1"))
                mock_notify.assert_called_with("Запись чата для streamer1 отключена.")

            # Model should reflect recordChat == False
            rows = [launcher.model.data(launcher.model.index(i, 0), qt_launcher.ChannelModel.Entry)
                    for i in range(launcher.model.rowCount())]
            self.assertEqual(len(rows), 1)
            self.assertFalse(rows[0]["recordChat"])

            lock = QLockFile(str(self.positions_path) + ".lock")
            self.assertTrue(lock.tryLock(0))
            try:
                with patch.object(launcher, "_notify") as notify:
                    launcher.toggleChannelChat("streamer1")
                    self.assertIn("Не удалось изменить запись чата", notify.call_args.args[0])
            finally:
                lock.unlock()
            self.assertFalse(pos_gui.is_streamer_chat_enabled("streamer1"))

            self.positions_path.write_text("{broken", encoding="utf-8")

            # startRecording passes STREAMCHATRECORDER_RECORD_CHAT="0"
            with patch.object(launcher, "_spawn") as mock_spawn:
                launcher.startRecording("streamer1", False)
                self.assertTrue(mock_spawn.called)
                env = mock_spawn.call_args[0][1]
                self.assertEqual(env.get("STREAMCHATRECORDER_RECORD_CHAT"), "0")

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 required for ChatPositionEditor tests")
    def test_chat_position_editor_record_chat_checkbox(self):
        from PySide6.QtWidgets import QApplication
        from lib import chat_position_editor as editor

        app = QApplication.instance() or QApplication([sys.argv[0]])
        pos_gui.set_streamer_chat_enabled("streamer_edit", False)

        with patch.object(editor, "get_stream_preview", return_value=(None, "Нет кадра")):
            dialog = editor.ChatPositionEditor("streamer_edit")
            self.assertTrue(hasattr(dialog, "record_chat"))
            self.assertFalse(dialog.record_chat.isChecked())

            # Check it and save
            dialog.record_chat.setChecked(True)
            dialog._save()

            self.assertTrue(pos_gui.is_streamer_chat_enabled("streamer_edit"))

            dialog = editor.ChatPositionEditor("streamer_edit")
            self.assertTrue(dialog.record_chat.isChecked())
            pos_gui.toggle_streamer_chat_enabled("streamer_edit")
            dialog.opacity.setValue(47)
            dialog._save()
            saved = pos_gui.load_chat_position("streamer_edit")
            self.assertEqual(saved["opacity"], 47)
            self.assertFalse(saved["record_chat"])

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 required for QML tests")
    def test_qml_channel_card_chat_controls(self):
        from PySide6.QtCore import QObject, QUrl
        from PySide6.QtQml import QQmlApplicationEngine
        from PySide6.QtWidgets import QApplication
        from lib import qt_launcher

        app = QApplication.instance() or QApplication([sys.argv[0]])
        repo_root = Path(__file__).resolve().parent.parent

        streamers = [{"login": "streamer_qml", "display_name": "StreamerQML"}]
        with patch.object(qt_launcher.channels, "ensure_dirs"), \
             patch.object(qt_launcher.channels, "load_streamer_history", return_value=streamers), \
             patch.object(qt_launcher.channels, "get_cached_avatar_path", return_value=""), \
             patch.object(qt_launcher, "get_default_directory", return_value=self.temp_dir.name), \
             patch.object(qt_launcher, "load_gui_settings", return_value={"record_chat": True}), \
             patch.object(qt_launcher.windows_startup, "is_autostart_enabled", return_value=False), \
             patch.object(qt_launcher.recording_sessions, "list_sessions", return_value=[]):
            launcher = qt_launcher.Launcher(repo_root, auto_refresh=False)
            self.addCleanup(launcher._event_timer.stop)
            self.addCleanup(launcher._status_timer.stop)
            self.addCleanup(launcher._session_timer.stop)
            self.addCleanup(launcher._pool.shutdown)
            self.addCleanup(launcher._tray_pool.shutdown)

            engine = QQmlApplicationEngine()
            engine.rootContext().setContextProperty("backend", launcher)
            main_qml = repo_root / "qml" / "Main.qml"
            engine.load(QUrl.fromLocalFile(str(main_qml)))
            self.assertEqual(len(engine.rootObjects()), 1)
            window = engine.rootObjects()[0]
            window.show()
            try:
                app.processEvents()
                channel_list = window.findChild(QObject, "channelList")
                self.assertIsNotNone(channel_list)
                card = channel_list.property("currentItem")
                self.assertIsNotNone(card)

                chat_btn = card.findChild(QObject, "chatPositionButton")
                self.assertIsNotNone(chat_btn)
                self.assertEqual(chat_btn.property("opacity"), 1.0)
                self.assertIn("Открыть редактор позиции чата", chat_btn.property("hint"))

                # Toggle chat off via launcher
                launcher.toggleChannelChat("streamer_qml")
                app.processEvents()

                self.assertAlmostEqual(chat_btn.property("opacity"), 0.65, places=2)
                self.assertIn("запись чата отключена", chat_btn.property("hint"))

                # Check menu item
                menu_item = card.findChild(QObject, "chatToggleMenuItem")
                self.assertIsNotNone(menu_item)
                self.assertEqual(menu_item.property("text"), "Включить запись чата")
            finally:
                window.hide()
                app.processEvents()
                del engine


if __name__ == "__main__":
    unittest.main()
