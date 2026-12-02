"""Exercise the Russian and English public UI without network or user state."""

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 Essentials required")
class PublicLocalizationTests(unittest.TestCase):
    def test_both_languages_load_main_credits_support_and_chat_editor(self):
        code = """
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QMetaObject, QObject, QPointF, QUrl, Qt
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from lib import qt_launcher
from lib.chat_position_editor import ChatPositionEditor
from lib.i18n import install_qml_translation, ui_language

app = QApplication(["Stream & Chat Recorder locale test"])
install_qml_translation(app)
ru = ui_language() == "ru"

with (
    patch.object(qt_launcher.channels, "load_streamer_history", return_value=[{"login": "alinadef"}]),
    patch.object(qt_launcher.windows_startup, "is_autostart_enabled", return_value=False),
):
    backend = qt_launcher.Launcher(Path.cwd(), auto_refresh=False)
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda values: warnings.extend(item.toString() for item in values))
    engine.rootContext().setContextProperty("backend", backend)
    engine.setInitialProperties({"width": 444, "height": 500})
    engine.load(QUrl.fromLocalFile(str(Path.cwd() / "qml" / "Main.qml")))
    assert engine.rootObjects(), warnings
    window = engine.rootObjects()[0]
    window.show()
    QTest.qWait(100)
    try:
        assert window.title().startswith("Stream & Chat Recorder ")
        header = window.property("header")
        header_buttons = [
            window.findChild(QQuickItem, name)
            for name in ("settingsButton", "changeGlobalDirectoryButton")
        ]
        assert all(header_buttons)
        for width, height in ((920, 620), (738, 620), (700, 620), (444, 500), (920, 620)):
            window.resize(width, height)
            QTest.qWait(35)
            for button in header_buttons:
                assert button.isVisible()
                top = button.mapToItem(header, QPointF())
                bottom = button.mapToItem(header, QPointF(button.width(), button.height()))
                geometry = (width, height, button.objectName(), top, bottom, header.height())
                assert 0 <= top.x() < bottom.x() <= header.width(), geometry
                assert 0 <= top.y() < bottom.y() <= header.height() - 1, geometry
            if width == 920:
                assert header.height() == 79
        window.resize(444, 500)
        QTest.qWait(35)
        record_chat = window.findChild(QQuickItem, "recordChatToggle")
        assert record_chat.property("text") == ("Записывать чат" if ru else "Record chat")
        disable_dialog = window.findChild(QObject, "disableChatDialog")
        assert disable_dialog.property("title") == ("Отключить запись чата?" if ru else "Disable chat capture?")
        def _find_visual(item, name):
            if item.objectName() == name:
                return item
            for child in item.childItems():
                found = _find_visual(child, name)
                if found is not None:
                    return found
            return None
        settings_dlg = window.findChild(QObject, "settingsDialog")
        settings_content = settings_dlg.property("contentItem")
        for obj_name in ("delete_source_after_chatSwitch", "cleanup_recording_artifactsSwitch", "process_notificationsSwitch"):
            assert _find_visual(settings_content, obj_name) is not None, obj_name
        credits = window.findChild(QObject, "creditsDialog")
        assert QMetaObject.invokeMethod(credits, "open")
        QTest.qWait(300)
        assert credits.property("title") == ("Благодарности" if ru else "Credits")
        dedication = credits.findChild(QQuickItem, "alinaDedication")
        assert bool(dedication) == ru
        if dedication:
            assert dedication.isVisible()

        support = credits.findChild(QQuickItem, "supportProjectButton")
        label = "Поддержать проект" if ru else "Support the project"
        assert support.property("text") == label
        point = support.mapToScene(QPointF(support.width() / 2, support.height() / 2)).toPoint()
        QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=point)
        assert credits.property("title") == label
        assert not credits.findChild(QQuickItem, "alinaDedication")
        assert not warnings, warnings
    finally:
        window.hide()
        backend._pool.shutdown()
        backend._tray_pool.shutdown()

editor = ChatPositionEditor("")
editor.resize(440, 300)
editor.show()
app.processEvents()
try:
    title = "Редактор чата" if ru else "Chat layout editor"
    assert editor.windowTitle() == title + " · Stream & Chat Recorder"
    assert editor.findChild(QPushButton, "save").text() == ("Сохранить" if ru else "Save")
    assert editor.priority.itemText(1) == ("Низкий" if ru else "Low")
    assert editor.preset.itemText(1) == ("Справа сверху" if ru else "Top right")
    editor.preview._update_document(380, 18)
    sample = "Добрый вечер, чат!" if ru else "Good evening, chat!"
    assert sample in editor.preview.document.toPlainText()
finally:
    editor.close()
"""
        project = Path(__file__).resolve().parents[1]
        for locale in ("ru_RU", "en_US"):
            with self.subTest(locale=locale), tempfile.TemporaryDirectory() as directory:
                env = dict(
                    os.environ,
                    QT_QPA_PLATFORM="offscreen",
                    QT_QUICK_BACKEND="software",
                    STREAMCHATRECORDER_LOCALE=locale,
                    STREAMCHATRECORDER_DATA_DIR=directory,
                    STREAMCHATRECORDER_DOWNLOAD_DIR=directory,
                )
                subprocess.run(
                    [sys.executable, "-X", "utf8", "-c", code],
                    cwd=project,
                    env=env,
                    check=True,
                    timeout=20,
                )
