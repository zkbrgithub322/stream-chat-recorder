"""Exercise the standard profile across app restarts and installation changes."""

from contextlib import contextmanager
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from lib import app_paths, recording_sessions, twitch_user_service
from lib.chat_position_gui import DEFAULT_POSITION
from lib.recording_session import RecordingSession

try:
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication, QFileDialog
    from lib.chat_position_editor import ChatPositionEditor
    from lib.qt_launcher import Launcher
except ModuleNotFoundError as error:
    if error.name != "PySide6":
        raise
    QApplication = None


@unittest.skipIf(QApplication is None, "PySide6 required")
class PublicProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication(["Profile persistence test"])

    @contextmanager
    def launch_installation(self, directory):
        with (
            patch.object(sys, "frozen", True, create=True),
            patch.object(sys, "executable", str(directory / "StreamChatRecorder.exe")),
            patch.object(sys, "_MEIPASS", str(directory / "_internal"), create=True),
            patch.object(Launcher, "refresh"),
            patch.object(ChatPositionEditor, "_refresh_frame"),
        ):
            self.assertEqual(app_paths.program_dir(), directory)
            launcher = Launcher(directory, auto_refresh=False)
            try:
                yield launcher
            finally:
                launcher._event_timer.stop()
                launcher._status_timer.stop()
                launcher._session_timer.stop()
                launcher._pool.shutdown()
                launcher._tray_pool.shutdown()
                self.destroy_qt_object(launcher)

    @staticmethod
    def destroy_qt_object(obj):
        obj.deleteLater()
        QCoreApplication.sendPostedEvents(obj, QEvent.Type.DeferredDelete)

    @contextmanager
    def open_editor(self):
        editor = ChatPositionEditor("fixture_channel")
        try:
            yield editor
        finally:
            editor.close()
            self.destroy_qt_object(editor)

    def test_settings_channels_editor_and_sessions_survive_a_new_installation(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ):
            root = Path(directory).resolve()
            first_installation = root / "first-installation"
            second_installation = root / "second-installation"
            media = root / "recordings"
            for path in (first_installation, second_installation, media):
                path.mkdir()

            os.environ.pop(app_paths.DATA_DIR_ENV, None)
            os.environ.pop(app_paths.DOWNLOAD_DIR_ENV, None)
            profile_env = "LOCALAPPDATA" if sys.platform == "win32" else "XDG_DATA_HOME"
            os.environ[profile_env] = str(root / "first-profile")
            profile = root / "first-profile" / app_paths.APP_ID

            with self.launch_installation(first_installation) as launcher:
                self.assertEqual(app_paths.data_dir(), profile)
                self.assertEqual(launcher.model.rowCount(), 0)
                self.assertEqual(recording_sessions.list_sessions(), [])
                self.assertEqual(launcher.settings["recording_quality"], "auto")
                self.assertTrue(launcher.settings["record_chat"])

                launcher.addChannel("https://www.twitch.tv/fixture_channel")
                launcher.setPreference("record_chat", False)
                launcher.setRecordingQuality("1440")
                with patch.object(QFileDialog, "getExistingDirectory", return_value=str(media)):
                    launcher.chooseGlobalDirectory()

                with self.open_editor() as editor:
                    editor.opacity.setValue(83)
                    editor.window_mode.setCurrentIndex(1)
                    editor._save()

                session = RecordingSession("fixture_channel", media / "fixture.mp4")
                session.finish()
                session_id = session.snapshot()["session_id"]

            with self.launch_installation(second_installation) as launcher:
                self.assertEqual(app_paths.data_dir(), profile)
                self.assertEqual(launcher.model.rowCount(), 1)
                model = launcher.model
                self.assertEqual(model.data(model.index(0, 0), model.Entry)["login"], "fixture_channel")
                self.assertEqual(launcher.downloadDirectory, str(media))
                self.assertEqual(launcher.settings["recording_quality"], "1440")
                self.assertFalse(launcher.settings["record_chat"])

                with self.open_editor() as editor:
                    self.assertEqual(editor.opacity.value(), 83)
                    self.assertTrue(editor.open_maximized)

                rows = recording_sessions.list_sessions()
                self.assertEqual([row["session_id"] for row in rows], [session_id])
                self.assertEqual(rows[0]["channel"], "fixture_channel")
                self.assertEqual(rows[0]["output_path"], str(media / "fixture.mp4"))

            os.environ[profile_env] = str(root / "second-profile")
            with self.launch_installation(second_installation) as launcher:
                self.assertEqual(launcher.model.rowCount(), 0)
                self.assertEqual(twitch_user_service.load_streamer_history(), [])
                self.assertEqual(recording_sessions.list_sessions(), [])
                self.assertEqual(launcher.settings["recording_quality"], "auto")
                self.assertTrue(launcher.settings["record_chat"])
                self.assertEqual(launcher.downloadDirectory, str(Path.home() / "Downloads"))
                with self.open_editor() as editor:
                    self.assertEqual(editor.opacity.value(), DEFAULT_POSITION["opacity"])
                    self.assertFalse(editor.open_maximized)

            self.assertEqual(list(first_installation.iterdir()), [])
            self.assertEqual(list(second_installation.iterdir()), [])
