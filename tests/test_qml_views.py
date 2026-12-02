import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

try:
    from PySide6.QtCore import QMetaObject, QObject, QPointF, Qt, QUrl, Slot
    from PySide6.QtGui import QColor
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuick import QQuickWindow
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None

if QApplication is not None:
    from lib import qt_launcher
    from lib.launcher_recording import RecordingState
    from lib.recording_session_cleanup import CleanupEntry, CleanupFile, CleanupPlan


def _wait_until(predicate, timeout_ms=1000):
    deadline = time.monotonic() + timeout_ms / 1000.0
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        QTest.qWait(20)
    return True


@unittest.skipIf(QApplication is None, "PySide6 Essentials required")
class QuickViewsTests(unittest.TestCase):
    def test_main_and_dialogs_load_with_real_launcher(self):
        qt = QApplication.instance() or QApplication(["VodRecovery UI test"])
        source = Path(__file__).resolve().parents[1]
        editor_requests = []
        directory_requests = []

        class Launcher(qt_launcher.Launcher):
            @Slot(str)
            def openChatEditor(self, login):
                editor_requests.append(login)

            @Slot()
            def chooseGlobalDirectory(self):
                directory_requests.append(True)

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(qt_launcher.channels, "ensure_dirs"),
            patch.object(qt_launcher.channels, "get_history_file", return_value=str(Path(directory) / "streamers_history.json")),
            patch.object(qt_launcher.channels, "load_streamer_history", return_value=[{"login": "sample"}]) as load_history,
            patch.object(qt_launcher.channels, "get_cached_avatar_path", return_value=str(Path(directory) / "avatar.png")),
            patch.object(qt_launcher, "get_default_directory", return_value=directory),
            patch.object(qt_launcher, "load_gui_settings", return_value={
                "record_chat": True, "live_notifications": True,
                "live_sound": True, "hide_to_tray": False,
            }),
            patch.object(qt_launcher, "save_gui_settings") as save_preferences,
            patch.object(qt_launcher.windows_startup, "is_autostart_enabled", return_value=False),
            patch.object(qt_launcher.recording_sessions, "list_sessions", return_value=[]),
        ):
            launcher = Launcher(source, auto_refresh=False)
            self.addCleanup(launcher._pool.shutdown)
            self.addCleanup(launcher._tray_pool.shutdown)
            engine = QQmlApplicationEngine()
            warnings = []
            engine.warnings.connect(lambda entries: warnings.extend(error.toString() for error in entries))
            engine.rootContext().setContextProperty("backend", launcher)
            engine.setInitialProperties({"width": 680, "height": 500})
            engine.load(QUrl.fromLocalFile(str(source / "qml" / "Main.qml")))
            self.assertTrue(engine.rootObjects(), warnings)
            window = engine.rootObjects()[0]
            self.assertIsInstance(window, QQuickWindow)
            window.show()
            try:
                qt.processEvents()
                channel_list = window.findChild(QObject, "channelList")
                self.assertEqual(channel_list.property("count"), 1)
                card = channel_list.property("currentItem")
                self.assertIsNotNone(card)
                button = card.findChild(QObject, "chatPositionButton")
                self.assertIsNotNone(button)
                self.assertTrue(button.isVisible())
                self.assertGreater(button.mapToItem(card, QPointF()).x(), card.width() / 2)
                self.assertLessEqual(button.mapToItem(card, QPointF(button.width(), 0)).x(), card.width())
                click_point = button.mapToScene(QPointF(button.width() / 2, button.height() / 2)).toPoint()
                QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=click_point)
                self.assertEqual(editor_requests, ["sample"])

                more = card.findChild(QObject, "channelMoreButton")
                self.assertIsNotNone(more)
                launcher._info["sample"] = {"is_live": True, "viewers": 8,
                                            "game": "Just Chatting", "title": "Длинное название эфира " * 12}
                launcher._publish_channels()
                QTest.qWait(50)
                self.assertLessEqual(more.mapToItem(card, QPointF(more.width(), 0)).x(), card.width() - 13)
                self.assertGreater(button.mapToItem(card, QPointF()).x(), card.width() / 2)

                menu = card.findChild(QObject, "channelActionsMenu")
                self.assertIsNotNone(menu)
                more_point = more.mapToScene(QPointF(more.width() / 2, more.height() / 2)).toPoint()
                for dismiss in (
                    lambda: QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=more_point),
                    lambda: QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=QPointF(4, 4).toPoint()),
                    lambda: QTest.keyClick(window, Qt.Key.Key_Escape),
                ):
                    QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=more_point)
                    self.assertTrue(_wait_until(lambda: menu.property("opened")))
                    menu_items = menu.property("contentItem")
                    self.assertFalse(menu_items.contains(menu_items.mapFromScene(QPointF(more_point))))
                    dismiss()
                    self.assertTrue(_wait_until(lambda: not menu.property("visible")))

                QTest.mouseClick(window, Qt.MouseButton.RightButton, pos=card.mapToScene(QPointF(25, 25)).toPoint())
                self.assertTrue(_wait_until(lambda: menu.property("opened")))
                QTest.keyClick(window, Qt.Key.Key_Escape)
                self.assertTrue(_wait_until(lambda: not menu.property("visible")))

                change_dir_button = window.findChild(QObject, "changeGlobalDirectoryButton")
                self.assertIsNotNone(change_dir_button)
                self.assertTrue(change_dir_button.isVisible())
                self.assertLessEqual(change_dir_button.mapToScene(QPointF(change_dir_button.width(), 0)).x(), window.width())
                dir_point = change_dir_button.mapToScene(QPointF(change_dir_button.width() / 2, change_dir_button.height() / 2)).toPoint()
                QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=dir_point)
                self.assertEqual(directory_requests, [True])

                proxy_button = window.findChild(QObject, "proxyRecordingButton")
                direct_button = window.findChild(QObject, "directRecordingButton")
                help_button = window.findChild(QObject, "recordingRouteHelpButton")
                for route_button in (proxy_button, direct_button, help_button):
                    self.assertIsNotNone(route_button)
                    self.assertTrue(route_button.isVisible())
                    self.assertLessEqual(route_button.mapToScene(QPointF(route_button.width(), 0)).x(), window.width())
                self.assertTrue(proxy_button.property("primary"))
                self.assertFalse(direct_button.property("primary"))
                for route_button, direct in ((direct_button, True), (proxy_button, False)):
                    point = route_button.mapToScene(QPointF(route_button.width() / 2, route_button.height() / 2)).toPoint()
                    QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=point)
                    self.assertEqual(launcher.settings["direct_recording"], direct)
                    self.assertEqual(direct_button.property("primary"), direct)
                    self.assertEqual(proxy_button.property("primary"), not direct)
                    save_preferences.assert_called_with({"direct_recording": direct})
                point = help_button.mapToScene(QPointF(help_button.width() / 2, help_button.height() / 2)).toPoint()
                QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=point)
                route_help = window.findChild(QObject, "recordingRouteDialog")
                self.assertIsNotNone(route_help)
                self.assertTrue(_wait_until(lambda: route_help.property("opened")))
                self.assertLessEqual(route_help.property("height"), window.height())
                route_scroll = route_help.findChild(QObject, "dialogVerticalScrollBar")
                self.assertIsNotNone(route_scroll)
                self.assertEqual(route_scroll.property("size"), 1)
                self.assertFalse(route_scroll.isVisible())
                QTest.keyClick(window, Qt.Key.Key_Escape)
                self.assertTrue(_wait_until(lambda: not route_help.property("visible")))

                chat_toggle = window.findChild(QObject, "recordChatToggle")
                quality_label = window.findChild(QObject, "recordingQualityLabel")
                quality_combo = window.findChild(QObject, "recordingQualityCombo")
                self.assertIsNotNone(chat_toggle)
                self.assertIsNotNone(quality_label)
                self.assertIsNotNone(quality_combo)
                self.assertTrue(quality_combo.isVisible())
                self.assertEqual(quality_combo.property("currentText"), "Авто")
                chat_text = chat_toggle.property("contentItem")
                quality_value = quality_combo.property("contentItem")
                chat_baseline = chat_text.mapToScene(QPointF(0, chat_text.property("baselineOffset"))).y()
                for label in (quality_label, quality_value):
                    self.assertEqual(label.property("font"), chat_text.property("font"))
                    baseline = label.mapToScene(QPointF(0, label.property("baselineOffset"))).y()
                    self.assertAlmostEqual(baseline, chat_baseline, delta=1)
                self.assertEqual(quality_combo.height(), chat_toggle.height())
                self.assertEqual(quality_combo.mapToScene(QPointF()).y(), chat_toggle.mapToScene(QPointF()).y())
                quality_end = quality_combo.mapToScene(QPointF(quality_combo.width(), quality_combo.height()))
                route_start = proxy_button.mapToScene(QPointF())
                self.assertTrue(quality_end.x() < route_start.x() or quality_end.y() <= route_start.y())
                point = quality_combo.mapToScene(QPointF(quality_combo.width() / 2, quality_combo.height() / 2)).toPoint()
                for quality, label in (("720", "720p"), ("1080", "1080p"), ("1440", "2K (1440p)")):
                    with self.subTest(quality=quality):
                        QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=point)
                        self.assertTrue(_wait_until(lambda: quality_combo.property("down")))
                        QTest.keyClick(window, Qt.Key.Key_Down)
                        QTest.keyClick(window, Qt.Key.Key_Return)
                        self.assertTrue(_wait_until(lambda: not quality_combo.property("down")))
                        self.assertEqual(quality_combo.property("currentText"), label)
                        self.assertFalse(quality_value.property("truncated"), label)
                        self.assertEqual(launcher.settings["recording_quality"], quality)
                        save_preferences.assert_called_with({"recording_quality": quality})

                launcher.showLog("sample")
                for name in ("settingsDialog", "sessionsDialog", "logDialog", "changelogDialog"):
                    with self.subTest(dialog=name):
                        dialog = window.findChild(QObject, name)
                        self.assertIsNotNone(dialog)
                        self.assertTrue(QMetaObject.invokeMethod(dialog, "open"))
                        self.assertTrue(_wait_until(lambda d=dialog: d.property("opened")))
                        if name == "settingsDialog":
                            scroll = dialog.findChild(QObject, "settingsScrollView")
                            viewport = scroll.property("contentItem")
                            self.assertGreater(viewport.property("contentHeight"), viewport.height())
                            footer = [dialog.findChild(QObject, item)
                                      for item in ("testNotificationButton", "settingsDoneButton")]
                            footer_y = [item.mapToScene(QPointF(0, item.height())).y() for item in footer]
                            self.assertTrue(all(0 < y <= window.height() for y in footer_y))
                            viewport.setProperty("contentY", viewport.property("contentHeight") - viewport.height())
                            self.assertTrue(viewport.property("atYEnd"))
                            self.assertEqual([item.mapToScene(QPointF(0, item.height())).y() for item in footer], footer_y)

                            button = dialog.findChild(QObject, "creditsButton")
                            point = button.mapToScene(QPointF(button.width() / 2, button.height() / 2)).toPoint()
                            QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=point)
                            credits = window.findChild(QObject, "creditsDialog")
                            self.assertTrue(_wait_until(lambda: credits.property("opened")))
                            self.assertLessEqual(credits.property("height"), window.height())
                            self.assertTrue(dialog.property("opened"))

                            petal = credits.findChild(QObject, "dedicationPetal")
                            dedication = credits.findChild(QObject, "alinaDedication")
                            self.assertFalse(dedication.isVisible())
                            point = petal.mapToScene(QPointF(petal.width() / 2, petal.height() / 2)).toPoint()
                            QTest.mouseMove(window, point)
                            self.assertTrue(_wait_until(dedication.isVisible))
                            QTest.mouseMove(window, QPointF(6, 6).toPoint())
                            self.assertTrue(_wait_until(lambda: not dedication.isVisible()))

                            load_history.return_value = [{"login": "alinadef2", "display_name": "alinadef"}]
                            launcher._history_changed()
                            self.assertFalse(dedication.isVisible())
                            load_history.return_value = [{"login": "ALINADEF"}]
                            launcher._history_changed()
                            self.assertTrue(_wait_until(dedication.isVisible))
                            load_history.return_value = [{"login": "sample"}]
                            launcher._history_changed()
                            self.assertTrue(_wait_until(lambda: not dedication.isVisible()))

                            QTest.keyClick(window, Qt.Key.Key_Escape)
                            self.assertTrue(_wait_until(lambda: not credits.property("visible")))
                            self.assertTrue(dialog.property("opened"))
                        if name == "changelogDialog":
                            releases = launcher.releaseNotes
                            current = [entry["version"] for entry in releases if entry["current"]]
                            self.assertEqual(current, [f"v{launcher.version}"])
                            self.assertEqual(len(releases), 5)

                            view = dialog.findChild(QObject, "releaseTimeline")
                            self.assertIsNotNone(view)
                            flick = view.property("contentItem")
                            expected_titles = {entry["version"] for entry in releases}
                            displayed_titles = set()
                            items = [flick]
                            while items:
                                item = items.pop()
                                label = item.property("text")
                                if label in expected_titles:
                                    displayed_titles.add(label)
                                items.extend(item.childItems())
                            self.assertEqual(displayed_titles, expected_titles)
                            self.assertGreater(flick.property("contentHeight"), flick.height())
                            self.assertLessEqual(flick.property("contentWidth"), flick.width())
                            flick.setProperty("contentY", flick.property("contentHeight") - flick.height())
                            self.assertGreater(flick.property("contentY"), 0)

                            QTest.keyClick(window, Qt.Key.Key_Escape)
                            self.assertTrue(_wait_until(lambda: not dialog.property("visible")))
                            self.assertTrue(QMetaObject.invokeMethod(dialog, "open"))
                            self.assertTrue(_wait_until(lambda: dialog.property("opened")))
                            self.assertEqual(flick.property("contentY"), 0)
                        self.assertTrue(QMetaObject.invokeMethod(dialog, "close"))
                        self.assertTrue(_wait_until(lambda d=dialog: not d.property("visible")))
                load_history.return_value = [
                    {"login": "alinadef2", "display_name": "alinadef"},
                    {"login": "alinadef", "display_name": "Alinadef"},
                ]
                launcher._history_changed()
                self.assertTrue(_wait_until(lambda: channel_list.property("count") == 2))
                self.assertTrue(QMetaObject.invokeMethod(channel_list, "forceLayout"))
                cards = [item for item in channel_list.property("contentItem").childItems()
                         if item.objectName() == "channelCard"]
                special = next(item for item in cards if item.property("hasPetals"))
                ordinary = next(item for item in cards if not item.property("hasPetals"))
                self.assertIsNone(ordinary.findChild(QObject, "cardPetals"))
                petals = special.findChild(QObject, "cardPetals")
                self.assertIsNotNone(petals)
                self.assertTrue(_wait_until(lambda: 0 < petals.property("progress") < 1))
                special_chat = special.findChild(QObject, "chatPositionButton")
                point = special_chat.mapToScene(QPointF(special_chat.width() / 2, special_chat.height() / 2)).toPoint()
                QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=point)
                self.assertEqual(editor_requests, ["sample", "alinadef"])
                state = RecordingState("b" * 32, Path(directory), "recording", has_media=True)
                launcher._records["alinadef"] = state
                launcher._record_jobs["alinadef"] = state
                for batch in range(128):
                    lines = [f"[https @ 0x123] Opening 'https://example.test/segment/{'a' * 420}/{batch}.ts' for reading"] * 32
                    launcher._post(launcher._update_recording, "alinadef", state, lines)
                launcher._post(launcher._update_recording, "alinadef", state,
                               ["[VIDEO_STATUS] part=1 bytes=4194304 age=0 free=1073741824"])
                with patch.object(qt_launcher, "perf_counter", side_effect=[0.0, 0.007]):
                    launcher._drain()
                self.assertIsNone(state.video)
                self.assertTrue(_wait_until(lambda: state.video is not None))
                self.assertEqual(state.video[0], 4194304)
                self.assertIs(special.findChild(QObject, "cardPetals"), petals)
                self.assertTrue(petals.property("animate"))
                self.assertTrue(_wait_until(lambda: petals.property("progress") > 0.9, timeout_ms=8500))
                self.assertTrue(_wait_until(lambda: 0 < petals.property("progress") < 0.1))
                self.assertEqual(petals.property("opacity"), 1.0)
                window.hide()
                self.assertTrue(_wait_until(lambda: not petals.property("animate")))
                stopped_progress = petals.property("progress")
                QTest.qWait(100)
                self.assertEqual(petals.property("progress"), stopped_progress)
                window.show()
                self.assertTrue(_wait_until(lambda: petals.property("animate") and petals.property("progress") > 0.1))

                with patch.object(qt_launcher, "save_gui_settings", side_effect=OSError("read-only settings")) as reject:
                    quality_combo.forceActiveFocus()
                    QTest.keyClick(window, Qt.Key.Key_Up)
                    reject.assert_called_once_with({"recording_quality": "1080"})
                    self.assertEqual(launcher.settings["recording_quality"], "1440")
                    self.assertEqual(quality_combo.property("currentText"), "2K (1440p)")

                self.assertFalse(warnings, warnings)
            finally:
                window.hide()
                qt.processEvents()
                del engine

    def test_log_dialog_updates_smoothly_without_top_snap(self):
        qt = QApplication.instance() or QApplication(["VodRecovery Log UI test"])
        source = Path(__file__).resolve().parents[1]
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(qt_launcher.channels, "ensure_dirs"),
            patch.object(qt_launcher.channels, "get_history_file", return_value=str(Path(directory) / "streamers_history.json")),
            patch.object(qt_launcher.channels, "load_streamer_history", return_value=[{"login": "sample"}]),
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
            launcher = qt_launcher.Launcher(Path(directory), auto_refresh=False)
            self.addCleanup(launcher._pool.shutdown)
            self.addCleanup(launcher._tray_pool.shutdown)
            state = RecordingState("a" * 32, Path(directory), "recording")
            for idx in range(50):
                state.consume(f"Initial line {idx:03d} payload")
            launcher._records["sample"] = state
            launcher._record_jobs["sample"] = state
            engine = QQmlApplicationEngine()
            warnings = []
            engine.warnings.connect(lambda entries: warnings.extend(error.toString() for error in entries))
            engine.rootContext().setContextProperty("backend", launcher)
            engine.setInitialProperties({"width": 760, "height": 560})
            engine.load(QUrl.fromLocalFile(str(source / "qml" / "Main.qml")))
            self.assertTrue(engine.rootObjects(), warnings)
            window = engine.rootObjects()[0]
            window.show()
            try:
                qt.processEvents()
                launcher.showLog("sample")
                dialog = window.findChild(QObject, "logDialog")
                flick = dialog.findChild(QObject, "logFlickable")
                transcript = dialog.findChild(QObject, "logTranscript")
                self.assertTrue(QMetaObject.invokeMethod(dialog, "open"))
                self.assertTrue(_wait_until(lambda: dialog.property("opened")))
                qt.processEvents()
                self.assertTrue(dialog.property("following"))
                self.assertTrue(flick.property("atYEnd"))
                baseline_y = flick.property("contentY")
                self.assertGreater(baseline_y, 0)

                content_y_events = []
                flick.contentYChanged.connect(lambda: content_y_events.append(float(flick.property("contentY"))))

                for step in ("frame= 10 fps=30 time=00:00:05.00", "frame= 20 fps=30 time=00:00:10.00", "Appended status line"):
                    launcher._update_recording("sample", state, [step])
                    launcher._drain()
                    qt.processEvents()

                self.assertTrue(flick.property("atYEnd"))
                self.assertNotIn(0.0, content_y_events)
                self.assertIn("Appended status line", transcript.property("text"))

                # Scroll up to read history: following stops and contentY never moves on updates.
                flick.setProperty("contentY", 80.0)
                qt.processEvents()
                self.assertFalse(dialog.property("following"))
                content_y_events.clear()
                launcher._update_recording("sample", state, ["frame= 30 fps=30 time=00:00:15.00", "Another line"])
                launcher._drain()
                qt.processEvents()
                self.assertEqual(content_y_events, [])
                self.assertEqual(flick.property("contentY"), 80.0)
                self.assertIn("Another line", transcript.property("text"))

                # Filling the buffer drops both short lines and wrapped blocks.
                # Keep the same text and offset at the top of the visible area.
                buffer_size = state.log.maxlen
                buffered = [f"Buffered line {idx:03d}" + (" payload" * 40 if idx % 3 == 0 else "")
                            for idx in range(buffer_size)]
                launcher._update_recording("sample", state, buffered)
                launcher._drain()
                qt.processEvents()
                document = launcher._log_quick_doc.textDocument()
                layout = document.documentLayout()
                self.assertGreater(layout.blockBoundingRect(document.firstBlock()).height(),
                                   layout.blockBoundingRect(document.findBlockByNumber(1)).height())
                anchor_index = 150
                anchor = document.findBlockByNumber(anchor_index)
                anchor_text = anchor.text()
                flick.setProperty("contentY", layout.blockBoundingRect(anchor).top() + 15.0)
                qt.processEvents()
                offset = flick.property("contentY") - layout.blockBoundingRect(anchor).top()
                self.assertFalse(dialog.property("following"))

                added = [f"New log line {idx:03d}" for idx in range(20)]
                launcher._update_recording("sample", state, added)
                launcher._drain()
                qt.processEvents()
                anchor = document.findBlockByNumber(anchor_index - len(added))
                self.assertEqual(anchor.text(), anchor_text)
                self.assertAlmostEqual(flick.property("contentY") - layout.blockBoundingRect(anchor).top(), offset, places=1)
                self.assertFalse(dialog.property("following"))
                self.assertEqual(transcript.property("text"), "\n".join(state.log))
                self.assertFalse(document.isUndoRedoEnabled())
                self.assertEqual(document.availableUndoSteps(), 0)

                # A closed transcript must not lay out incoming log lines.
                self.assertTrue(QMetaObject.invokeMethod(dialog, "close"))
                self.assertTrue(_wait_until(lambda: not dialog.property("visible")))
                self.assertIsNone(launcher._log_quick_doc)
                previous_text = transcript.property("text")
                launcher._update_recording("sample", state, ["Recorded while the log was closed"])
                launcher._drain()
                qt.processEvents()
                self.assertEqual(transcript.property("text"), previous_text)
                self.assertIn("Recorded while the log was closed", launcher.logText)

                launcher.showLog("sample")
                self.assertTrue(QMetaObject.invokeMethod(dialog, "open"))
                self.assertTrue(_wait_until(lambda: dialog.property("opened") and flick.property("atYEnd")))
                self.assertEqual(transcript.property("text"), "\n".join(state.log))
                self.assertFalse(warnings, warnings)
            finally:
                window.hide()
                qt.processEvents()
                del engine

    def test_short_narrow_window_keeps_content_and_dialog_actions_reachable(self):
        qt = QApplication.instance() or QApplication(["VodRecovery compact views test"])
        source = Path(__file__).resolve().parents[1]
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(qt_launcher.channels, "ensure_dirs"),
            patch.object(qt_launcher.channels, "get_history_file", return_value=str(Path(directory) / "history.json")),
            patch.object(qt_launcher.channels, "load_streamer_history",
                         return_value=[{"login": f"streamer_{index}"} for index in range(17)]),
            patch.object(qt_launcher, "get_default_directory", return_value=directory),
            patch.object(qt_launcher, "load_gui_settings", return_value={"record_chat": True}),
            patch.object(qt_launcher, "save_gui_settings"),
            patch.object(qt_launcher.windows_startup, "is_autostart_enabled", return_value=False),
            patch.object(qt_launcher.recording_sessions, "list_sessions", return_value=[]),
        ):
            launcher = qt_launcher.Launcher(source, auto_refresh=False)
            self.addCleanup(launcher._pool.shutdown)
            self.addCleanup(launcher._tray_pool.shutdown)
            engine = QQmlApplicationEngine()
            warnings = []
            engine.warnings.connect(lambda entries: warnings.extend(error.toString() for error in entries))
            engine.rootContext().setContextProperty("backend", launcher)
            engine.setInitialProperties({"width": 440, "height": 300})
            engine.load(QUrl.fromLocalFile(str(source / "qml" / "Main.qml")))
            self.assertTrue(engine.rootObjects(), warnings)
            window = engine.rootObjects()[0]
            window.show()

            def find(name):
                item = window.findChild(QObject, name)
                self.assertIsNotNone(item, name)
                return item

            def assert_fits(item):
                top = item.mapToScene(QPointF())
                bottom = item.mapToScene(QPointF(item.width(), item.height()))
                self.assertGreaterEqual(top.x(), 0, item.objectName())
                self.assertGreaterEqual(top.y(), 0, item.objectName())
                self.assertLessEqual(bottom.x(), window.width(), item.objectName())
                self.assertLessEqual(bottom.y(), window.height(), item.objectName())

            try:
                qt.processEvents()
                box = find("channelInput")
                channels = find("channelList")
                self.assertTrue(window.property("scrollSetup"))
                self.assertGreater(channels.height(), 140)
                self.assertGreater(channels.property("contentHeight"), channels.height())
                self.assertTrue(find("pinOfferBanner").isVisible())
                assert_fits(box)
                assert_fits(find("settingsButton"))
                assert_fits(find("changeGlobalDirectoryButton"))
                box.setProperty("text", "draft")

                for name, done, scroller in (
                    ("settingsDialog", "settingsDoneButton", "settingsScrollView"),
                    ("creditsDialog", "creditsDoneButton", "creditsScrollView"),
                    ("recordingRouteDialog", "recordingRouteDoneButton", "recordingRouteScrollView"),
                    ("sessionsDialog", "sessionsDoneButton", None),
                    ("logDialog", "", None),
                    ("changelogDialog", "", None),
                    ("offlineRecordDialog", "forceRecordButton", None),
                ):
                    with self.subTest(dialog=name):
                        dialog = find(name)
                        self.assertTrue(QMetaObject.invokeMethod(dialog, "open"))
                        self.assertTrue(_wait_until(lambda: dialog.property("opened")))
                        self.assertGreaterEqual(dialog.property("x"), 0)
                        self.assertGreaterEqual(dialog.property("y"), 0)
                        self.assertLessEqual(dialog.property("width"), window.width())
                        self.assertLessEqual(dialog.property("height"), window.height())
                        if done:
                            assert_fits(find(done))
                        if scroller:
                            view = find(scroller)
                            viewport = view.property("contentItem")
                            bar = view.findChild(QObject, "dialogVerticalScrollBar")
                            self.assertGreater(viewport.property("contentHeight"), viewport.height())
                            self.assertIsNotNone(bar)
                            self.assertTrue(bar.isVisible())
                            if name == "recordingRouteDialog":
                                self.assertTrue(QMetaObject.invokeMethod(bar, "increase"))
                                self.assertGreater(viewport.property("contentY"), 0)
                            viewport.setProperty("contentY", viewport.property("contentHeight") - viewport.height())
                            self.assertTrue(viewport.property("atYEnd"))
                            assert_fits(find(done))
                            if name == "recordingRouteDialog":
                                window.resize(680, 500)
                                self.assertTrue(_wait_until(lambda: not bar.isVisible()))
                                self.assertEqual(bar.property("size"), 1)
                                window.resize(440, 300)
                                self.assertTrue(_wait_until(bar.isVisible))
                        if name == "sessionsDialog":
                            listing, details = find("sessionList"), find("sessionDetails")
                            self.assertGreater(listing.height(), 60)
                            self.assertGreater(details.height(), 60)
                            self.assertLess(listing.mapToScene(QPointF(listing.width(), 0)).x(),
                                            details.mapToScene(QPointF()).x())
                            window.resize(440, 460)
                            qt.processEvents()
                            self.assertLess(listing.mapToScene(QPointF(0, listing.height())).y(),
                                            details.mapToScene(QPointF()).y())
                            window.resize(440, 300)
                            qt.processEvents()

                            self.assertTrue(_wait_until(lambda: not launcher.sessionsBusy))
                            session_id = "a" * 32
                            launcher._set_sessions([dict(session_id=session_id, channel="alice", state="completed",
                                                         created="22.11.2026", can_retry=False, canOpen=False)], "")
                            menu_button = find("sessionCleanupMenuButton")
                            assert_fits(menu_button)
                            self.assertTrue(menu_button.property("enabled"))
                            files = tuple(CleanupFile(str(Path(directory) / f"file-{index}-[{session_id}].mp4"),
                                                      "recording", 50, ()) for index in range(20))
                            plan = CleanupPlan(Path(directory), True, (CleanupEntry(session_id, files),), ())
                            with (patch.object(qt_launcher, "plan_session_cleanup", return_value=plan) as prepare,
                                  patch.object(qt_launcher, "execute_session_cleanup") as execute):
                                self.assertTrue(QMetaObject.invokeMethod(menu_button, "clicked"))
                                menu = find("sessionCleanupMenu")
                                self.assertTrue(_wait_until(lambda: menu.property("opened")))
                                self.assertTrue(QMetaObject.invokeMethod(find("cleanupAllFilesAction"), "triggered"))
                                self.assertTrue(QMetaObject.invokeMethod(menu, "close"))
                                confirm_dialog = find("sessionCleanupDialog")
                                self.assertTrue(_wait_until(lambda: confirm_dialog.property("opened")))
                                prepare.assert_called_once_with(None, include_files=True, busy_ids=set())
                                self.assertIn(files[-1].path, find("sessionCleanupFiles").property("text"))
                                cancel = find("sessionCleanupCancelButton")
                                self.assertTrue(cancel.hasActiveFocus())
                                assert_fits(cancel)
                                assert_fits(find("sessionCleanupConfirmButton"))
                                QTest.keyClick(window, Qt.Key.Key_Escape)
                                self.assertTrue(_wait_until(lambda: not confirm_dialog.property("visible")))
                                self.assertEqual(launcher.sessionCleanupPreview, {})
                                execute.assert_not_called()
                        QTest.keyClick(window, Qt.Key.Key_Escape)
                        self.assertTrue(_wait_until(lambda: not dialog.property("visible")))

                window.resize(700, 560)
                qt.processEvents()
                self.assertFalse(window.property("scrollSetup"))
                self.assertEqual(find("channelInput").property("text"), "draft")
                assert_fits(box)
                self.assertFalse(warnings, warnings)
            finally:
                window.hide()
                qt.processEvents()
                del engine

    def test_window_uses_compact_default_size_and_persists_resize(self):
        import json
        import stream_chat_recorder_gui as entry

        qt = QApplication.instance() or QApplication(["VodRecovery Size test"])
        source = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "gui_settings.json"
            with (
                patch.object(entry, "get_gui_config_path", return_value=str(settings_path)),
                patch.object(qt_launcher.channels, "ensure_dirs"),
                patch.object(qt_launcher.channels, "get_history_file", return_value=str(Path(directory) / "streamers_history.json")),
                patch.object(qt_launcher.channels, "load_streamer_history", return_value=[]),
                patch.object(qt_launcher.channels, "get_cached_avatar_path", return_value=str(Path(directory) / "avatar.png")),
                patch.object(qt_launcher, "get_default_directory", return_value=directory),
                patch.object(qt_launcher.windows_startup, "is_autostart_enabled", return_value=False),
                patch.object(qt_launcher.recording_sessions, "list_sessions", return_value=[]),
            ):
                launcher = qt_launcher.Launcher(source, auto_refresh=False)
                self.addCleanup(launcher._pool.shutdown)
                self.addCleanup(launcher._tray_pool.shutdown)
                engine = QQmlApplicationEngine()
                engine.rootContext().setContextProperty("backend", launcher)
                engine.load(QUrl.fromLocalFile(str(source / "qml" / "Main.qml")))
                self.assertTrue(engine.rootObjects())
                window = engine.rootObjects()[0]
                window.show()
                try:
                    qt.processEvents()
                    self.assertEqual((window.width(), window.height()), (762, 730))
                    window.resize(790, 620)
                    qt.processEvents()
                    window.showMaximized()
                    self.assertTrue(_wait_until(settings_path.is_file))
                    saved = json.loads(settings_path.read_text(encoding="utf-8"))
                    self.assertEqual((saved["window_width"], saved["window_height"]), (790, 620))
                finally:
                    window.hide()
                    qt.processEvents()
                    del engine

                reopened = qt_launcher.Launcher(source, auto_refresh=False)
                self.addCleanup(reopened._pool.shutdown)
                self.addCleanup(reopened._tray_pool.shutdown)
                engine2 = QQmlApplicationEngine()
                engine2.rootContext().setContextProperty("backend", reopened)
                engine2.load(QUrl.fromLocalFile(str(source / "qml" / "Main.qml")))
                window2 = engine2.rootObjects()[0]
                window2.show()
                try:
                    qt.processEvents()
                    self.assertEqual((window2.width(), window2.height()), (790, 620))
                finally:
                    window2.hide()
                    qt.processEvents()
                    del engine2

    def test_channel_and_sessions_menus_render_minimal_colored_icons(self):
        qt = QApplication.instance() or QApplication(["StreamChatRecorder Menu Icons test"])
        source = Path(__file__).resolve().parents[1]
        chat_enabled = [True]
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(qt_launcher.channels, "ensure_dirs"),
            patch.object(qt_launcher.channels, "get_history_file", return_value=str(Path(directory) / "streamers_history.json")),
            patch.object(qt_launcher.channels, "load_streamer_history", return_value=[{"login": "sample"}]),
            patch.object(qt_launcher.channels, "get_cached_avatar_path", return_value=str(Path(directory) / "avatar.png")),
            patch.object(qt_launcher, "load_all_chat_positions", return_value={}),
            patch.object(qt_launcher, "streamer_chat_preference", side_effect=lambda _pos, _login: chat_enabled[0]),
            patch.object(qt_launcher, "get_default_directory", return_value=directory),
            patch.object(qt_launcher, "load_gui_settings", return_value={"record_chat": True, "pin_streamers": True}),
            patch.object(qt_launcher, "save_gui_settings"),
            patch.object(qt_launcher.windows_startup, "is_autostart_enabled", return_value=False),
            patch.object(qt_launcher.recording_sessions, "list_sessions", return_value=[]),
        ):
            launcher = qt_launcher.Launcher(source, auto_refresh=False)
            self.addCleanup(launcher._pool.shutdown)
            self.addCleanup(launcher._tray_pool.shutdown)
            engine = QQmlApplicationEngine()
            warnings = []
            engine.warnings.connect(lambda entries: warnings.extend(error.toString() for error in entries))
            engine.rootContext().setContextProperty("backend", launcher)
            engine.setInitialProperties({"width": 680, "height": 500})
            engine.load(QUrl.fromLocalFile(str(source / "qml" / "Main.qml")))
            self.assertTrue(engine.rootObjects(), warnings)
            window = engine.rootObjects()[0]
            window.show()

            def verify_menu_items(menu_obj, expected_count):
                items = [
                    child for child in menu_obj.findChildren(QObject)
                    if child.property("iconName") is not None and child.objectName() != "menuItemIcon"
                ]
                self.assertEqual(len(items), expected_count)
                colors = set()
                for item in items:
                    icon_name = item.property("iconName")
                    self.assertTrue(bool(icon_name))
                    color = QColor(item.property("iconColor"))
                    self.assertTrue(color.isValid())
                    self.assertNotEqual(color.name().lower(), "#bbb0c7")
                    colors.add(color.name().lower())
                    icon_item = item.findChild(QObject, "menuItemIcon")
                    self.assertIsNotNone(icon_item, icon_name)
                    self.assertTrue(icon_item.property("source").toString().startswith("data:image/svg+xml;utf8,"), icon_name)
                    self.assertEqual(icon_item.property("paintedWidth"), 16, icon_name)
                    self.assertEqual(icon_item.property("paintedHeight"), 16, icon_name)
                    self.assertEqual(icon_item.property("width"), 16)
                    self.assertEqual(icon_item.property("height"), 16)
                    label_item = item.findChild(QObject, "menuItemLabel")
                    self.assertIsNotNone(label_item, icon_name)
                    self.assertFalse(label_item.property("truncated"), label_item.property("text"))
                self.assertEqual(len(colors), expected_count)
                return items

            def count_popup_colored_pixels(menu_obj):
                QTest.qWait(40)
                qt.processEvents()
                bg = menu_obj.property("background")
                origin = bg.mapToScene(QPointF(0, 0))
                qimg = window.grabWindow()
                x0 = max(0, int(origin.x()))
                y0 = max(0, int(origin.y()))
                x1 = min(qimg.width(), x0 + max(1, int(bg.width())))
                y1 = min(qimg.height(), y0 + max(1, int(bg.height())))
                return sum(
                    1
                    for y in range(y0, y1)
                    for x in range(x0, x1)
                    if (px := qimg.pixelColor(x, y)).saturation() > 100 and px.value() > 120
                )

            try:
                qt.processEvents()
                channel_list = window.findChild(QObject, "channelList")
                card = channel_list.property("currentItem")
                self.assertIsNotNone(card)
                more = card.findChild(QObject, "channelMoreButton")
                menu = card.findChild(QObject, "channelActionsMenu")
                more_point = more.mapToScene(QPointF(more.width() / 2, more.height() / 2)).toPoint()
                QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=more_point)
                self.assertTrue(_wait_until(lambda: menu.property("opened")))
                qt.processEvents()

                verify_menu_items(menu, 10)
                pin_item = card.findChild(QObject, "pinMenuItem")
                auto_item = card.findChild(QObject, "autoRecordMenuItem")
                chat_item = card.findChild(QObject, "chatToggleMenuItem")
                self.assertEqual(pin_item.property("iconName"), "pin")
                self.assertEqual(auto_item.property("iconName"), "auto-record")
                self.assertEqual(chat_item.property("iconName"), "chat-off")

                chat_enabled[0] = False
                launcher._history["sample"].update({"pinned": True, "auto_record": True})
                launcher._publish_channels()
                qt.processEvents()
                self.assertEqual(pin_item.property("iconName"), "pin-off")
                self.assertEqual(auto_item.property("iconName"), "auto-record-off")
                self.assertEqual(chat_item.property("iconName"), "chat")

                channel_pixels = [count_popup_colored_pixels(menu)]
                self.assertGreater(channel_pixels[0], 0)
                for _ in range(2):
                    self.assertTrue(QMetaObject.invokeMethod(menu, "close"))
                    self.assertTrue(_wait_until(lambda: not menu.property("visible")))
                    QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=more_point)
                    self.assertTrue(_wait_until(lambda: menu.property("opened")))
                    qt.processEvents()
                    verify_menu_items(menu, 10)
                    channel_pixels.append(count_popup_colored_pixels(menu))
                self.assertEqual(channel_pixels, [channel_pixels[0]] * 3)

                self.assertTrue(QMetaObject.invokeMethod(menu, "close"))
                self.assertTrue(_wait_until(lambda: not menu.property("visible")))

                sessions_dialog = window.findChild(QObject, "sessionsDialog")
                self.assertTrue(QMetaObject.invokeMethod(sessions_dialog, "open"))
                self.assertTrue(_wait_until(lambda: sessions_dialog.property("opened")))
                self.assertTrue(_wait_until(lambda: not launcher.sessionsBusy))
                launcher._set_sessions([dict(session_id="a" * 32, channel="sample", state="completed",
                                             created="03.12.2026", can_retry=False, canOpen=False)], "")
                qt.processEvents()

                cleanup_button = window.findChild(QObject, "sessionCleanupMenuButton")
                cleanup_menu = window.findChild(QObject, "sessionCleanupMenu")
                self.assertTrue(QMetaObject.invokeMethod(cleanup_button, "clicked"))
                self.assertTrue(_wait_until(lambda: cleanup_menu.property("opened")))
                qt.processEvents()
                cleanup_items = verify_menu_items(cleanup_menu, 4)
                self.assertEqual([item.property("iconName") for item in cleanup_items],
                                 ["list-remove", "trash", "list-clear", "trash-all"])
                cleanup_px1 = count_popup_colored_pixels(cleanup_menu)
                self.assertGreater(cleanup_px1, 0)

                self.assertTrue(QMetaObject.invokeMethod(cleanup_menu, "close"))
                self.assertTrue(_wait_until(lambda: not cleanup_menu.property("visible")))
                self.assertTrue(QMetaObject.invokeMethod(cleanup_button, "clicked"))
                self.assertTrue(_wait_until(lambda: cleanup_menu.property("opened")))
                qt.processEvents()
                verify_menu_items(cleanup_menu, 4)
                self.assertEqual(count_popup_colored_pixels(cleanup_menu), cleanup_px1)

                self.assertTrue(QMetaObject.invokeMethod(cleanup_menu, "close"))
                self.assertTrue(QMetaObject.invokeMethod(sessions_dialog, "close"))
                self.assertFalse(warnings, warnings)
            finally:
                window.hide()
                qt.processEvents()
                del engine
