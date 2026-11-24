"""Tests for default CPU priority setting across streamers."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lib import chat_position_gui as pos_gui
from stream_chat_recorder_gui import load_gui_settings


class DefaultPriorityTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.base_dir = Path(self.temp_dir.name)
        self.cfg_dir = self.base_dir / "config"
        self.cfg_dir.mkdir(parents=True, exist_ok=True)
        self.gui_settings_path = str(self.cfg_dir / "gui_settings.json")
        self.positions_path = str(self.cfg_dir / "chat_positions.json")
        self.enterContext(patch("stream_chat_recorder_gui.get_gui_config_path", return_value=self.gui_settings_path))
        self.enterContext(patch.object(pos_gui, "get_positions_config_path", return_value=self.positions_path))

    def test_default_priority_fallback_and_normalization(self):
        self.assertEqual(pos_gui.get_default_priority(), "Normal")
        self.assertEqual(pos_gui.normalize_priority("Низкий"), "Low")
        self.assertEqual(pos_gui.normalize_priority("низкий"), "Low")
        self.assertEqual(pos_gui.normalize_priority("Обычный"), "Normal")
        self.assertEqual(pos_gui.normalize_priority("Высокий"), "High")
        self.assertEqual(pos_gui.normalize_priority("Очень высокий"), "Extra High")
        self.assertEqual(pos_gui.normalize_priority("invalid_value"), "Normal")

    def test_set_default_priority_persists_and_returns_canonical(self):
        canonical = pos_gui.set_default_priority("Низкий")
        self.assertEqual(canonical, "Low")
        self.assertEqual(pos_gui.get_default_priority(), "Low")
        settings = load_gui_settings()
        self.assertEqual(settings.get("default_priority"), "Low")

    def test_load_chat_position_uses_default_priority_when_missing(self):
        positions = {
            "channel_without_priority": {
                "x": 100, "y": 200, "width": 400, "height": 600,
                "opacity": 50, "font_size": 14, "layout": "overlay"
            },
            "channel_with_custom_priority": {
                "x": 0, "y": 0, "width": 500, "height": 700,
                "opacity": 70, "font_size": 16, "layout": "overlay",
                "priority": "High"
            }
        }
        Path(self.positions_path).write_text(json.dumps(positions), encoding="utf-8")

        pos_gui.set_default_priority("Low")

        # Channel with no priority gets the global default ("Low")
        loaded_no_p = pos_gui.load_chat_position("channel_without_priority")
        self.assertEqual(loaded_no_p["priority"], "Low")
        self.assertEqual(loaded_no_p["x"], 100)

        # Channel with explicit priority keeps its custom priority ("High")
        loaded_custom = pos_gui.load_chat_position("channel_with_custom_priority")
        self.assertEqual(loaded_custom["priority"], "High")

        # Unknown/new channel gets the global default ("Low")
        loaded_new = pos_gui.load_chat_position("unknown_streamer")
        self.assertEqual(loaded_new["priority"], "Low")

    def test_apply_default_priority_to_all_updates_saved_channels(self):
        positions = {
            "streamer1": {"x": 10, "y": 20, "width": 300, "height": 500, "priority": "High"},
            "streamer2": {"x": 30, "y": 40, "width": 400, "height": 600, "priority": "Normal"},
            "streamer3": {"x": 50, "y": 60, "width": 500, "height": 700}
        }
        Path(self.positions_path).write_text(json.dumps(positions), encoding="utf-8")

        pos_gui.set_default_priority("Low")
        count = pos_gui.apply_default_priority_to_all("Low")
        self.assertEqual(count, 3)

        saved = json.loads(Path(self.positions_path).read_text(encoding="utf-8"))
        self.assertEqual(saved["streamer1"]["priority"], "Low")
        self.assertEqual(saved["streamer2"]["priority"], "Low")
        self.assertEqual(saved["streamer3"]["priority"], "Low")
        # Other fields preserved
        self.assertEqual(saved["streamer1"]["x"], 10)
        self.assertEqual(saved["streamer2"]["width"], 400)

    def test_launcher_default_priority_slots(self):
        from PySide6.QtWidgets import QApplication
        from lib.qt_launcher import Launcher
        app = QApplication.instance() or QApplication(["test"])

        with patch("lib.qt_launcher.channels.load_streamer_history", return_value=[]), \
             patch("lib.qt_launcher.windows_startup.is_autostart_enabled", return_value=False):
            launcher = Launcher(self.base_dir, auto_refresh=False)
            self.addCleanup(launcher._pool.shutdown)
            self.addCleanup(launcher._tray_pool.shutdown)

            self.assertEqual(launcher._settings.get("default_priority"), "Normal")

            # Change default priority
            launcher.setDefaultPriority("Высокий")
            self.assertEqual(launcher._settings.get("default_priority"), "High")
            self.assertEqual(pos_gui.get_default_priority(), "High")

            # Apply to all streamers
            positions = {"streamer_a": {"x": 0, "y": 0, "width": 100, "height": 100, "priority": "Low"}}
            Path(self.positions_path).write_text(json.dumps(positions), encoding="utf-8")

            notified = []
            launcher.priorityFeedback.connect(lambda message, failed: notified.append((message, failed)))
            launcher.applyPriorityToAllStreamers()

            self.assertIn("применён", notified[-1][0])
            self.assertFalse(notified[-1][1])
            saved = json.loads(Path(self.positions_path).read_text(encoding="utf-8"))
            self.assertEqual(saved["streamer_a"]["priority"], "High")

            with patch("stream_chat_recorder_gui._write_settings_json", side_effect=PermissionError):
                launcher.setDefaultPriority("Low")
            self.assertEqual(launcher.settings["default_priority"], "High")
            self.assertEqual(pos_gui.get_default_priority(), "High")
            self.assertTrue(notified[-1][1])

            Path(self.positions_path).write_text("{broken", encoding="utf-8")
            launcher.applyPriorityToAllStreamers()
            self.assertTrue(notified[-1][1])
            self.assertEqual(Path(self.positions_path).read_text(encoding="utf-8"), "{broken")

    def test_editor_and_bulk_respect_the_same_lock(self):
        from PySide6.QtCore import QLockFile

        path = Path(self.positions_path)
        initial = '{"channel": {"x": 200}}'
        path.write_text(initial, encoding="utf-8")
        lock = QLockFile(self.positions_path + ".lock")
        self.assertTrue(lock.tryLock(0))
        try:
            with self.assertRaises(OSError):
                pos_gui.apply_default_priority_to_all("High")
            with self.assertRaises(OSError):
                pos_gui.save_chat_position("channel", {"opacity": 33})
            self.assertEqual(path.read_text(encoding="utf-8"), initial)
        finally:
            lock.unlock()
        pos_gui.save_chat_position("channel", {"opacity": 33})
        self.assertEqual(pos_gui.apply_default_priority_to_all("High"), 1)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["channel"],
                         {"x": 200, "opacity": 33, "priority": "High"})

    def test_new_profile_inherits_current_priority_instead_of_default_layout_priority(self):
        path = Path(self.positions_path)
        path.write_text('{"default": {"x": 100, "priority": "Normal"}, "legacy": {"priority": "idle"}}',
                        encoding="utf-8")
        pos_gui.set_default_priority("Low")
        pos_gui.save_chat_position("other", {"opacity": 42})
        pos_gui.set_default_priority("High")
        self.assertEqual(pos_gui.load_chat_position("new")["priority"], "High")
        self.assertEqual(pos_gui.load_chat_position("new")["x"], 100)
        self.assertEqual(pos_gui.load_chat_position("other")["priority"], "High")
        self.assertEqual(pos_gui.load_chat_position("legacy")["priority"], "Idle")

    def test_global_priority_update_preserves_malformed_settings(self):
        path = Path(self.gui_settings_path)
        path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            pos_gui.set_default_priority("Low")
        self.assertEqual(path.read_text(encoding="utf-8"), "{broken")


if __name__ == "__main__":
    unittest.main()
