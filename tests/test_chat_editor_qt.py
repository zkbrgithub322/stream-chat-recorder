"""Offline regression coverage for the Qt chat editor and its CLI boundary."""

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class ChatEditorQtTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 is not installed")
    def test_preview_outline_keeps_bright_text_with_inline_emotes(self):
        code = """
from unittest.mock import patch

from PySide6.QtCore import QUrl
from PySide6.QtGui import QColor, QImage, QTextDocument
from PySide6.QtWidgets import QApplication
from lib import chat_position_editor as editor
from lib.chat_position_gui import DEFAULT_POSITION

app = QApplication([])
preview = editor.ChatPreview(dict(DEFAULT_POSITION, x=100, y=100, width=426, height=720, font_size=18))
preview.resize(1920, 1080)
preview.background = QImage(1920, 1080, QImage.Format.Format_RGB32)
preview.background.fill(QColor("#777777"))
synthetic_emote = QImage(20, 26, QImage.Format.Format_RGB32)
synthetic_emote.fill(QColor("#ffee44"))
preview.emotes = {"Sparkle": synthetic_emote}
samples = (*editor.SAMPLE, ("sub", "Synthetic_01", "#65a9ff", "Sparkle"))
with patch.object(editor, "SAMPLE", samples):
    image = preview.grab().toImage()
assert preview.document.defaultFont().family() == "Inter"
assert preview.document.defaultFont().pixelSize() == 18
assert preview.outline_document.size() == preview.document.size()
white = sum(
    all(channel >= 225 for channel in image.pixelColor(x, y).getRgb()[:3])
    for x in range(210, 510) for y in range(110, 790)
)
assert white > 500, white
assert all(image.pixelColor(x, 815).name() == "#343434" for x in range(210, 510))

images = []
block = preview.document.begin()
while block.isValid():
    fragment = block.begin()
    while not fragment.atEnd():
        fmt = fragment.fragment().charFormat()
        if fmt.isImageFormat():
            images.append(fmt.toImageFormat().name())
        fragment += 1
    block = block.next()
assert {"mod", "sub", "vip", "Sparkle"} <= set(images)
assert images.count("Sparkle") == 2
for name in ("mod", "sub", "vip"):
    source = QImage(str(editor.ASSETS / "preview_badges" / f"{name}.png"))
    assert (source.width(), source.height()) == (36, 36)
    assert preview.badges[name] == source
    for document in (preview.document, preview.outline_document):
        placeholder = document.resource(QTextDocument.ResourceType.ImageResource, QUrl(name))
        assert isinstance(placeholder, QImage) and placeholder.pixelColor(0, 0).alpha() == 0
"""
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", STREAMCHATRECORDER_LOCALE="ru")
        subprocess.run([sys.executable, "-X", "utf8", "-c", code], check=True, env=env, timeout=20)

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 is not installed")
    def test_preview_badge_centers_on_nickname_with_and_without_tall_emote(self):
        code = """
from unittest.mock import patch

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication
from lib import chat_position_editor as editor
from lib.chat_position_gui import DEFAULT_POSITION

app = QApplication([])
for size in (12, 28):
    for with_emote in (False, True):
        position = dict(DEFAULT_POSITION, x=100, y=100, width=460, height=720, font_size=size, outline=False)
        preview = editor.ChatPreview(position)
        preview.resize(1920, 1080)
        preview.background = QImage(1920, 1080, QImage.Format.Format_RGB32)
        preview.background.fill(QColor("#777777"))
        badge = QImage(36, 36, QImage.Format.Format_RGB32)
        badge.fill(QColor("#ff00ff"))
        tall_emote = QImage(26, 42, QImage.Format.Format_RGB32)
        tall_emote.fill(QColor("#0000ff"))
        preview.badges = {"mod": badge}
        preview.emotes = {"Wave": tall_emote}
        sample = (("mod", "Mixg_42", "#00ff00", "Wave" if with_emote else "hi"),)
        with patch.object(editor, "SAMPLE", sample):
            image = preview.grab().toImage()

        assert preview.document.defaultFont().pixelSize() == size
        layout = preview.document.begin().layout()
        line = layout.lineAt(0)
        content_top = 820 - size - preview.document.size().height()
        baseline = content_top + layout.position().y() + line.y() + line.ascent()
        badge_rows, nick_rows = set(), set()
        for y in range(round(baseline - 1.25 * size), round(baseline + 1.25 * size)):
            for x in range(100, 100 + 7 * size):
                red, green, blue, _ = image.pixelColor(x, y).getRgb()
                if min(red, blue) > 175 and green < 100:
                    badge_rows.add(y)
                if green > 125 and green > 2 * max(red, blue):
                    nick_rows.add(y)
        case = (size, with_emote)
        assert len(badge_rows) >= size and len(nick_rows) >= size / 2, (case, badge_rows, nick_rows)
        badge_center_twice = min(badge_rows) + max(badge_rows)
        nick_center_twice = min(nick_rows) + max(nick_rows)
        assert abs(badge_center_twice - nick_center_twice) <= 4, (case, badge_center_twice, nick_center_twice)
        preview.close()
"""
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", STREAMCHATRECORDER_LOCALE="ru")
        subprocess.run([sys.executable, "-X", "utf8", "-c", code], check=True, env=env, timeout=20)

    def test_recording_core_import_has_no_gui_runtime_dependency(self):
        code = """
import sys
from lib import chat_position_gui
import stream_chat_recorder
assert 'tkinter' not in sys.modules
assert 'PySide6' not in sys.modules
"""
        subprocess.run([sys.executable, "-X", "utf8", "-c", code], check=True, timeout=10)

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 is not installed")
    def test_drag_keyboard_save_and_cancel_use_existing_json_schema(self):
        code = """
import json
from pathlib import Path
import sys
from unittest.mock import patch

from PIL import Image
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from lib import chat_position_gui as settings
from lib import chat_position_editor as editor

positions = Path(sys.argv[1])
source = positions.with_name("frame.png")
Image.new("RGB", (1280, 720), "#7160a2").save(source)
app = QApplication([])
old = {"test": {"x": 400, "opacity": 42, "custom": "retained"}, "other": {"y": 200}}
positions.write_text(json.dumps(old), encoding="utf-8")
with patch.object(settings, "get_positions_config_path", return_value=str(positions)), \
     patch.object(editor, "get_positions_config_path", return_value=str(positions)):
    dialog = editor.ChatPositionEditor("test", source)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    dialog.show()
    for _ in range(30):
        if not dialog.preview.background.isNull():
            break
        QTest.qWait(30)
    assert dialog.preview.background.size().width() == 1280
    assert not dialog.grab().isNull()
    assert dialog.preview.box[0] == 400

    QTest.keyClick(dialog.preview, Qt.Key.Key_Left, Qt.KeyboardModifier.ShiftModifier)
    assert dialog.preview.box[0] == 398
    left, top, scale = dialog.preview._transform()
    x, y, width, height = dialog.preview.box
    center = QPoint(round(left + (x + width / 2) * scale), round(top + (y + height / 2) * scale))
    QTest.mousePress(dialog.preview, Qt.MouseButton.LeftButton, pos=center)
    QTest.mouseMove(dialog.preview, center + QPoint(round(50 * scale), 0))
    QTest.mouseRelease(dialog.preview, Qt.MouseButton.LeftButton, pos=center + QPoint(round(50 * scale), 0))
    assert abs(dialog.preview.box[0] - 448) <= 2, dialog.preview.box

    dialog.reject()
    assert json.loads(positions.read_text(encoding="utf-8")) == old
    assert dialog.saved["x"] == 400
    with patch.object(editor, "get_stream_preview", return_value=(None, "Нет кадра")):
        dialog = editor.ChatPositionEditor("test")
        dialog._apply_preset(7)
        dialog.opacity.setValue(29)
        dialog.font_size.setValue(18)
        dialog.outline.setChecked(False)
        dialog._save()
    saved = json.loads(positions.read_text(encoding="utf-8"))
    assert saved["other"] == old["other"]
    assert saved["test"] == {
        "x": 720, "y": 640, "width": 480, "height": 420, "opacity": 29, "font_size": 18,
        "layout": "overlay", "outline": False, "custom": "retained",
    }, saved
    with patch.object(editor, "get_stream_preview", return_value=(None, "Нет кадра")):
        dialog = editor.ChatPositionEditor("test")
        assert dialog.priority.currentData() is None
        settings.apply_default_priority_to_all("High")
        dialog.opacity.setValue(31)
        dialog._save()
        assert dialog.saved["priority"] == "High"
        assert dialog.saved["opacity"] == 31

        dialog = editor.ChatPositionEditor("test")
        dialog._reset()
        dialog._save()
        saved = json.loads(positions.read_text(encoding="utf-8"))
        assert "priority" not in saved["test"]
        assert saved["other"]["priority"] == "High"
assert not positions.with_suffix(".json.lock").exists()
"""
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "positions.json")
            env = dict(os.environ, QT_QPA_PLATFORM="offscreen", STREAMCHATRECORDER_LOCALE="ru",
                       STREAMCHATRECORDER_DATA_DIR=folder)
            subprocess.run([sys.executable, "-X", "utf8", "-c", code, path],
                           check=True, env=env, timeout=20)
