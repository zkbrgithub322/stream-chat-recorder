"""Verify the launcher requests consent before preparing recording tools."""

from contextlib import ExitStack
import os
from pathlib import Path
import tempfile
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from lib.app_paths import CHAT_RENDERING_TOOLS, RECORDING_TOOLS

try:
    from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPointF, QUrl, Qt
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from lib import qt_launcher
    from lib.tool_setup import ToolSetupProgress
except ModuleNotFoundError as error:
    if error.name != "PySide6":
        raise
    QApplication = None


@unittest.skipIf(QApplication is None, "PySide6 Essentials required")
class ToolSetupGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication(["Tool setup consent tests"])

    def setUp(self):
        context = ExitStack()
        self.addCleanup(context.close)
        directory = Path(context.enter_context(tempfile.TemporaryDirectory()))
        context.enter_context(patch.dict(os.environ, {
            "STREAMCHATRECORDER_DATA_DIR": str(directory / "profile"),
            "STREAMCHATRECORDER_DOWNLOAD_DIR": str(directory / "media"),
        }))
        self.available = set(RECORDING_TOOLS) | set(CHAT_RENDERING_TOOLS)
        context.enter_context(patch.object(qt_launcher, "automatic_tools_enabled", return_value=True))
        self.resolve = context.enter_context(patch.object(qt_launcher, "find_external_tool", side_effect=self._find))
        self.install = context.enter_context(patch.object(qt_launcher, "ensure_tools"))
        context.enter_context(patch.object(qt_launcher.windows_startup, "is_autostart_enabled", return_value=False))
        context.enter_context(patch.object(qt_launcher.channels, "load_streamer_history",
                                           return_value=[{"login": "fixture_channel"}]))
        self.launcher = qt_launcher.Launcher(directory, auto_refresh=False)
        self.addCleanup(self._destroy_launcher, self.launcher)
        self.requests = []
        self.launcher.toolSetupRequested.connect(lambda: self.requests.append(self.launcher.toolSetup["state"]))
        self.spawn = context.enter_context(patch.object(self.launcher, "_spawn"))

    @staticmethod
    def _destroy_launcher(launcher):
        launcher._event_timer.stop()
        launcher._status_timer.stop()
        launcher._session_timer.stop()
        launcher._pool.shutdown()
        launcher._tray_pool.shutdown()
        launcher.deleteLater()
        QCoreApplication.sendPostedEvents(launcher, QEvent.Type.DeferredDelete)

    def _find(self, name):
        return f"{name}.exe" if name in self.available else None

    def _wait_until(self, condition):
        deadline = monotonic() + 4
        while not condition() and monotonic() < deadline:
            QTest.qWait(15)
        self.assertTrue(condition(), self.launcher.toolSetup)

    def _wait_state(self, state):
        self._wait_until(lambda: self.launcher.toolSetup["state"] == state)

    def _check_missing(self, *missing):
        self.available.difference_update(missing)
        self.launcher.checkToolSetup()
        self._wait_state("missing")
        self._wait_until(lambda: len(self.requests) == 1)
        self.install.assert_not_called()

    def test_startup_lists_missing_tools_without_downloading(self):
        self._check_missing("ffprobe", "TwitchDownloaderCLI")
        self.assertEqual({call.args[0] for call in self.resolve.call_args_list}, self.available | {
            "ffprobe", "TwitchDownloaderCLI",
        })
        self.assertTrue(self.launcher.toolSetup["tools"])
        self.spawn.assert_not_called()

    def test_startup_with_working_tools_does_not_open_a_dialog(self):
        self.launcher.checkToolSetup()
        self._wait_state("ready")
        self.assertEqual(self.requests, [])
        self.install.assert_not_called()

    def test_after_deferral_record_wait_and_retry_require_consent(self):
        self._check_missing("ffmpeg")
        session_id = "a" * 32
        with patch.object(self.launcher, "_session_by_id", return_value={
            "session_id": session_id, "can_retry": True,
        }):
            for request_number, action in enumerate((
                lambda: self.launcher.startRecording("fixture_channel", False),
                lambda: self.launcher.startRecording("fixture_channel", True),
                lambda: self.launcher.processSession(session_id),
            ), start=2):
                with self.subTest(request_number=request_number):
                    self.launcher.dismissToolSetup()
                    action()
                    self._wait_until(lambda: len(self.requests) == request_number)
        self.install.assert_not_called()
        self.spawn.assert_not_called()

    def test_deferral_is_remembered_when_the_program_reopens(self):
        self._check_missing("yt-dlp")
        self.launcher.dismissToolSetup()
        reopened = qt_launcher.Launcher(self.launcher.directory, auto_refresh=False)
        self.addCleanup(self._destroy_launcher, reopened)
        requested = []
        reopened.toolSetupRequested.connect(lambda: requested.append(True))
        reopened.checkToolSetup()
        self._wait_until(lambda: reopened.toolSetup["state"] == "missing")
        self.assertEqual(requested, [])
        self.install.assert_not_called()

    def test_deferred_chat_renderer_allows_recording_without_chat(self):
        self._check_missing("TwitchDownloaderCLI")
        self.launcher.dismissToolSetup()
        self.launcher.setPreference("record_chat", False)
        self.launcher.startRecording("fixture_channel", False)
        self._wait_until(lambda: self.spawn.call_count == 1)
        command, environment, *_ = self.spawn.call_args.args
        self.assertIn("--record", command)
        self.assertEqual(environment["STREAMCHATRECORDER_TOOL_DOWNLOADS"], "0")
        self.install.assert_not_called()

    def test_confirmation_installs_only_missing_tools_and_reports_progress(self):
        self._check_missing("ffmpeg", "ffprobe")
        release_download = Event()

        def install(names, *, progress, **options):
            progress(ToolSetupProgress("FFmpeg", "downloading", 16, 64))
            if not release_download.wait(timeout=6):
                raise OSError("Installer fixture did not finish")
            self.available.update(names)

        self.install.side_effect = install
        try:
            self.launcher.beginToolSetup()
            self.launcher.beginToolSetup()
            self._wait_until(lambda: (
                self.launcher.toolSetup["phase"] == "downloading"
                and self.launcher.toolSetup["received"] == 16
            ))
            self.assertEqual(self.launcher.toolSetup["current"], "ffmpeg")
            self.assertEqual(self.launcher.toolSetup["total"], 64)
            self.install.assert_called_once()
            self.assertEqual(set(self.install.call_args.args[0]), {"ffmpeg", "ffprobe"})
            self.spawn.assert_not_called()
        finally:
            release_download.set()
        self._wait_state("ready")

    def test_failure_is_visible_and_retry_requires_another_click(self):
        self._check_missing("yt-dlp")

        def install(names, **options):
            if self.install.call_count == 1:
                raise OSError("Installer fixture network error")
            self.available.update(names)

        self.install.side_effect = install
        self.launcher.beginToolSetup()
        self._wait_state("error")
        self.assertTrue(self.launcher.toolSetup["error"])
        self.install.assert_called_once()
        self.launcher.beginToolSetup()
        self._wait_state("ready")
        self.assertEqual(self.install.call_count, 2)
        self.spawn.assert_not_called()

    def test_cancel_asks_worker_to_stop_and_does_not_restart_setup(self):
        self._check_missing("ffmpeg")

        def install(names, *, should_stop, progress, **options):
            progress(ToolSetupProgress("FFmpeg", "downloading", 0, 64))
            deadline = monotonic() + 6
            while not should_stop():
                if monotonic() > deadline:
                    raise OSError("Installer fixture was not cancelled")
                sleep(0.01)
            raise InterruptedError

        self.install.side_effect = install
        self.launcher.beginToolSetup()
        self._wait_until(lambda: self.launcher.toolSetup["phase"] == "downloading")
        self.launcher.cancelToolSetup()
        self._wait_state("cancelled")
        self.install.assert_called_once()
        self.spawn.assert_not_called()

    def test_small_window_shows_consent_and_live_progress(self):
        self.available.clear()
        release_download = Event()

        def install(names, *, progress, **options):
            progress(ToolSetupProgress("yt-dlp", "downloading", 16, 64))
            if not release_download.wait(timeout=6):
                raise OSError("Installer fixture did not finish")
            self.available.update(names)

        self.install.side_effect = install
        root = Path(__file__).resolve().parents[1]
        engine = QQmlApplicationEngine()
        engine.rootContext().setContextProperty("backend", self.launcher)
        engine.setInitialProperties({"width": 440, "height": 300})
        engine.load(QUrl.fromLocalFile(str(root / "qml" / "Main.qml")))
        self.assertTrue(engine.rootObjects())
        window = engine.rootObjects()[0]
        window.show()
        try:
            dialog = window.findChild(QObject, "toolSetupDialog")
            self.assertIsNotNone(dialog)
            self._wait_until(lambda: dialog.property("opened"))
            self.install.assert_not_called()

            def click_button(name):
                button = dialog.findChild(QQuickItem, name)
                self.assertIsNotNone(button)
                point = button.mapToScene(QPointF(button.width() / 2, button.height() / 2)).toPoint()
                self.assertTrue(0 <= point.x() < window.width())
                self.assertTrue(0 <= point.y() < window.height())
                QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=point)

            click_button("toolSetupLaterButton")
            self._wait_until(lambda: not dialog.property("opened"))
            self.install.assert_not_called()

            self.launcher.openToolSetup()
            self._wait_state("missing")
            self._wait_until(lambda: dialog.property("opened"))
            click_button("toolSetupInstallButton")

            progress = dialog.findChild(QQuickItem, "toolSetupProgressBar")
            self.assertIsNotNone(progress)
            self._wait_until(lambda: progress.isVisible() and progress.property("value") == 0.25)
            center = QPointF(progress.width() / 2, progress.height() / 2)
            self.assertTrue(0 <= progress.mapToScene(center).y() < window.height())
            parent = progress.parentItem()
            while parent is not None:
                if parent.clip():
                    point = progress.mapToItem(parent, center)
                    self.assertTrue(0 <= point.y() < parent.height(), parent)
                parent = parent.parentItem()
        finally:
            release_download.set()
            window.hide()
            engine.deleteLater()
            QCoreApplication.sendPostedEvents(engine, QEvent.Type.DeferredDelete)
        self._wait_state("ready")
