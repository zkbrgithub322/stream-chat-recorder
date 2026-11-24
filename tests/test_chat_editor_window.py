"""Regression coverage for the chat editor's window controls."""

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest


class ChatEditorWindowTests(unittest.TestCase):
    def run_editor_check(self, code):
        with tempfile.TemporaryDirectory() as folder:
            env = dict(os.environ, QT_QPA_PLATFORM="offscreen", STREAMCHATRECORDER_LOCALE="ru",
                       STREAMCHATRECORDER_DATA_DIR=folder)
            subprocess.run([sys.executable, "-X", "utf8", "-c", code, folder], env=env, check=True, timeout=20)

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 is not installed")
    def test_editor_can_maximize_and_restore(self):
        self.run_editor_check("""
from pathlib import Path
import sys
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from lib import chat_position_editor as editor

app = QApplication([])
with patch.object(editor, "load_chat_position", return_value=editor.DEFAULT_POSITION), \
     patch.object(editor, "get_positions_config_path", return_value=str(Path(sys.argv[1]) / "positions.json")):
    dialog = editor.ChatPositionEditor("")
buttons = Qt.WindowType.WindowMinMaxButtonsHint
assert dialog.windowFlags() & buttons == buttons
dialog.show()
app.processEvents()
normal_geometry = dialog.geometry()
dialog.showMaximized()
app.processEvents()
assert dialog.isMaximized()
dialog.showNormal()
app.processEvents()
assert not dialog.isMaximized()
assert dialog.geometry() == normal_geometry
dialog.close()
""")

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 is not installed")
    def test_editor_reopens_in_selected_mode_and_keeps_normal_geometry(self):
        self.run_editor_check("""
from pathlib import Path
import sys
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
from lib import chat_position_editor as editor

app = QApplication([])
with patch.object(editor, "load_chat_position", return_value=editor.DEFAULT_POSITION), \
     patch.object(editor, "get_positions_config_path", return_value=str(Path(sys.argv[1]) / "positions.json")), \
     patch.object(editor.ChatPositionEditor, "_refresh_frame"):
    first = editor.ChatPositionEditor("alice")
    first.setGeometry(24, 60, 740, 500)
    first.show()
    app.processEvents()
    assert not first.isMaximized()
    expected = first.geometry()
    first.window_mode.setCurrentIndex(1)
    first.reject()

    second = editor.ChatPositionEditor("bob")
    second.show()
    app.processEvents()
    assert second.window_mode.currentIndex() == 1
    assert second.isMaximized()
    second.window_mode.setCurrentIndex(0)
    second.close()

    third = editor.ChatPositionEditor("alice")
    third.show()
    app.processEvents()
    assert third.window_mode.currentIndex() == 0
    assert not third.isMaximized()
    assert third.geometry() == expected, (third.geometry(), expected)
    third.close()
""")

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 is not installed")
    def test_editor_side_panel_stays_top_aligned_when_tall(self):
        self.run_editor_check("""
from pathlib import Path
import sys
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QLabel, QWidget
from lib import chat_position_editor as editor

app = QApplication([])
with patch.object(editor, "load_chat_position", return_value=editor.DEFAULT_POSITION), \
     patch.object(editor, "get_positions_config_path", return_value=str(Path(sys.argv[1]) / "positions.json")):
    dialog = editor.ChatPositionEditor("")
dialog.resize(1920, 1080)
dialog.show()
app.processEvents()

fields = dialog.findChild(QWidget, "editorContent")
layout = fields.layout()
assert layout.itemAt(layout.count() - 1).spacerItem() is not None
labels = [widget for widget in fields.findChildren(QLabel) if widget.text()]
assert labels and all(label.geometry().height() <= 32 for label in labels), [
    (label.text(), label.geometry().height()) for label in labels
]
assert dialog.outline.geometry().bottom() < 520, dialog.outline.geometry()
dialog.close()
""")

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 is not installed")
    def test_compact_editor_has_preview_scroll_and_visible_save(self):
        self.run_editor_check("""
from pathlib import Path
import sys
from unittest.mock import patch

from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QApplication, QPushButton, QScrollArea
from lib import chat_position_editor as editor

app = QApplication([])
with patch.object(editor, "load_chat_position", return_value=editor.DEFAULT_POSITION), \\
     patch.object(editor, "get_positions_config_path", return_value=str(Path(sys.argv[1]) / "positions.json")):
    dialog = editor.ChatPositionEditor("")
dialog.resize(440, 300)
dialog.show()
scroll = dialog.findChild(QScrollArea, "editorFieldsScroll")
save = dialog.findChild(QPushButton, "save")
for width, height in ((440, 300), (500, 440), (640, 360)):
    dialog.resize(width, height)
    app.processEvents()
    assert dialog.size().width() == width and dialog.size().height() == height, dialog.geometry()
    for widget in (dialog.preview, dialog.window_mode, dialog.clipboard_button, save, scroll):
        bounds = QRect(widget.mapTo(dialog, widget.rect().topLeft()), widget.size())
        assert widget.isVisible() and dialog.rect().contains(bounds), (widget, bounds, dialog.rect())
    assert scroll.viewport().height() > 50, scroll.viewport().height()
    assert scroll.verticalScrollBar().maximum() > 0
    for field in (dialog.preset, dialog.x_spin, dialog.font_size, dialog.priority):
        left = field.mapTo(scroll.viewport(), QPoint()).x()
        assert 0 <= left and left + field.width() <= scroll.viewport().width(), (field, left, field.width())
dialog.close()
""")

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 is not installed")
    def test_editor_priority_field_has_help_badge_and_description(self):
        self.run_editor_check("""
from pathlib import Path
import sys
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
from lib import chat_position_editor as editor

app = QApplication([])
with patch.object(editor, "load_chat_position", return_value=editor.DEFAULT_POSITION), \
     patch.object(editor, "get_positions_config_path", return_value=str(Path(sys.argv[1]) / "positions.json")):
    dialog = editor.ChatPositionEditor("")

assert hasattr(dialog, "priority_help_badge")
badge = dialog.priority_help_badge
assert badge.text() == "?"
assert "Приоритет процесса CPU" in badge.toolTip()
assert "FFmpeg" in badge.toolTip()
assert "TwitchDownloader" in badge.toolTip()
assert badge.toolTip() == dialog.priority.toolTip()
dialog.close()
""")
