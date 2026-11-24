import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from lib import twitch_user_service
from stream_chat_recorder_gui import load_gui_settings, save_gui_settings

try:
    from PySide6.QtCore import QPointF, Qt, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None

if QApplication is not None:
    from lib import qt_launcher


class StreamerPinningServiceTests(unittest.TestCase):
    def test_set_and_query_streamer_pinned(self):
        with tempfile.TemporaryDirectory() as tmp:
            history_file = Path(tmp) / "streamers_history.json"
            history_file.write_text(
                json.dumps([
                    {"login": "streamer1", "display_name": "Streamer 1", "last_recorded": ""},
                    {"login": "streamer2", "display_name": "Streamer 2", "last_recorded": ""},
                ]),
                encoding="utf-8",
            )
            with patch.object(twitch_user_service, "ensure_dirs"), \
                 patch.object(twitch_user_service, "get_history_file", return_value=str(history_file)):
                self.assertFalse(twitch_user_service.is_streamer_pinned("streamer1"))
                self.assertFalse(twitch_user_service.is_streamer_pinned("streamer2"))

                # Pin streamer 1
                success = twitch_user_service.set_streamer_pinned("streamer1", True)
                self.assertTrue(success)
                self.assertTrue(twitch_user_service.is_streamer_pinned("streamer1"))
                self.assertFalse(twitch_user_service.is_streamer_pinned("streamer2"))

                data = json.loads(history_file.read_text(encoding="utf-8"))
                s1 = next(item for item in data if item["login"] == "streamer1")
                self.assertTrue(s1.get("pinned"))

                # Unpin streamer 1
                success = twitch_user_service.set_streamer_pinned("streamer1", False)
                self.assertTrue(success)
                self.assertFalse(twitch_user_service.is_streamer_pinned("streamer1"))

                data = json.loads(history_file.read_text(encoding="utf-8"))
                s1 = next(item for item in data if item["login"] == "streamer1")
                self.assertNotIn("pinned", s1)

    def test_bump_preserves_pinned_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            history_file = Path(tmp) / "streamers_history.json"
            history_file.write_text(
                json.dumps([
                    {"login": "favorite", "display_name": "Favorite", "last_recorded": "", "pinned": True},
                ]),
                encoding="utf-8",
            )
            with patch.object(twitch_user_service, "ensure_dirs"), \
                 patch.object(twitch_user_service, "get_history_file", return_value=str(history_file)):
                bumped = twitch_user_service.add_or_bump_streamer("favorite", mark_recorded=True)
                self.assertTrue(bumped.get("pinned"))
                self.assertTrue(twitch_user_service.is_streamer_pinned("favorite"))


@unittest.skipIf(QApplication is None, "PySide6 Essentials required")
class StreamerPinningLauncherTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication(["test"])
        self.temp_dir = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_default_settings_include_pinning_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config" / "gui_settings.json"
            with patch("stream_chat_recorder_gui.get_gui_config_path", return_value=str(cfg_path)):
                settings = load_gui_settings()
                self.assertFalse(settings["pin_streamers"])
                self.assertFalse(settings["pin_prompt_dismissed"])

    def test_sorting_with_pinning_enabled_vs_disabled(self):
        history = [
            {"login": "alpha", "display_name": "Alpha", "last_recorded": "", "pinned": True},
            {"login": "beta", "display_name": "Beta", "last_recorded": "", "pinned": False},
            {"login": "gamma", "display_name": "Gamma", "last_recorded": "", "pinned": False},
        ]
        info = {
            "alpha": {"is_live": False, "viewers": 0},
            "beta": {"is_live": True, "viewers": 500},
            "gamma": {"is_live": True, "viewers": 100},
        }

        with (
            patch.object(qt_launcher.channels, "ensure_dirs"),
            patch.object(qt_launcher.channels, "load_streamer_history", return_value=history),
            patch.object(qt_launcher.channels, "get_cached_avatar_path", return_value=""),
            patch.object(qt_launcher, "get_default_directory", return_value=str(self.directory)),
            patch.object(qt_launcher, "load_gui_settings", return_value={"pin_streamers": False}),
            patch.object(qt_launcher.windows_startup, "is_autostart_enabled", return_value=False),
        ):
            launcher = qt_launcher.Launcher(self.directory, auto_refresh=False)
            self.addCleanup(launcher._event_timer.stop)
            self.addCleanup(launcher._status_timer.stop)
            self.addCleanup(launcher._session_timer.stop)
            self.addCleanup(launcher._pool.shutdown)
            self.addCleanup(launcher._tray_pool.shutdown)

            launcher._info = dict(info)
            launcher._publish_channels()

            # When pin_streamers is False, standard sorting: beta (live 500) -> gamma (live 100) -> alpha (offline)
            rows = [launcher.model.data(launcher.model.index(i, 0), qt_launcher.ChannelModel.Entry)
                    for i in range(launcher.model.rowCount())]
            self.assertEqual([r["login"] for r in rows], ["beta", "gamma", "alpha"])

            # Now enable pin_streamers: alpha (pinned) should move to top ahead of unpinned live streamers!
            launcher._settings["pin_streamers"] = True
            launcher._publish_channels()

            rows = [launcher.model.data(launcher.model.index(i, 0), qt_launcher.ChannelModel.Entry)
                    for i in range(launcher.model.rowCount())]
            self.assertEqual([r["login"] for r in rows], ["alpha", "beta", "gamma"])

    def test_offer_prompt_when_more_than_15_streamers(self):
        streamers_15 = [{"login": f"user{i}", "display_name": f"User {i}", "last_recorded": ""} for i in range(15)]
        streamers_16 = [{"login": f"user{i}", "display_name": f"User {i}", "last_recorded": ""} for i in range(16)]

        saved_settings = {}
        def mock_save_gui_settings(data):
            saved_settings.update(data)

        with (
            patch.object(qt_launcher.channels, "ensure_dirs"),
            patch.object(qt_launcher.channels, "load_streamer_history", return_value=streamers_15),
            patch.object(qt_launcher.channels, "get_cached_avatar_path", return_value=""),
            patch.object(qt_launcher, "get_default_directory", return_value=str(self.directory)),
            patch.object(qt_launcher, "load_gui_settings", return_value={"pin_streamers": False, "pin_prompt_dismissed": False}),
            patch.object(qt_launcher, "save_gui_settings", side_effect=mock_save_gui_settings),
            patch.object(qt_launcher.windows_startup, "is_autostart_enabled", return_value=False),
        ):
            launcher = qt_launcher.Launcher(self.directory, auto_refresh=False)
            self.addCleanup(launcher._event_timer.stop)
            self.addCleanup(launcher._status_timer.stop)
            self.addCleanup(launcher._session_timer.stop)
            self.addCleanup(launcher._pool.shutdown)
            self.addCleanup(launcher._tray_pool.shutdown)

            # Exactly 15 streamers -> shouldOfferPinning is False
            self.assertFalse(launcher.shouldOfferPinning)

            # 16 streamers (> 15) -> shouldOfferPinning becomes True
            with patch.object(qt_launcher.channels, "load_streamer_history", return_value=streamers_16):
                launcher._history_changed()
                self.assertTrue(launcher.shouldOfferPinning)

            # Dismiss offer
            launcher.dismissPinOffer()
            self.assertFalse(launcher.shouldOfferPinning)
            self.assertTrue(saved_settings.get("pin_prompt_dismissed"))

            # Reset and accept offer
            launcher._settings["pin_prompt_dismissed"] = False
            self.assertTrue(launcher.shouldOfferPinning)

            launcher.acceptPinOffer()
            self.assertFalse(launcher.shouldOfferPinning)
            self.assertTrue(launcher._settings["pin_streamers"])
            self.assertTrue(saved_settings.get("pin_streamers"))
            self.assertTrue(saved_settings.get("pin_prompt_dismissed"))

    def test_qml_views_display_pin_banner_and_card_controls(self):
        source = Path(__file__).resolve().parents[1]
        streamers = [{"login": f"user{i}", "display_name": f"User {i}", "last_recorded": "", "pinned": (i == 0)}
                     for i in range(16)]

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
                "pin_streamers": False, "pin_prompt_dismissed": False,
            }),
            patch.object(qt_launcher, "save_gui_settings"),
            patch.object(qt_launcher.windows_startup, "is_autostart_enabled", return_value=False),
            patch.object(qt_launcher.recording_sessions, "list_sessions", return_value=[]),
        ):
            launcher = qt_launcher.Launcher(source, auto_refresh=False)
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
            try:
                # Banner should be visible because > 15 streamers and pin_streamers is False
                banner = window.findChild(object, "pinOfferBanner")
                self.assertIsNotNone(banner)
                self.assertTrue(banner.property("visible"))

                # Settings dialog has pin switch
                settings_dialog = window.findChild(object, "settingsDialog")
                self.assertIsNotNone(settings_dialog)
                pin_switch = settings_dialog.findChild(object, "pinStreamersSwitch")
                self.assertIsNotNone(pin_switch)
                self.assertFalse(pin_switch.property("checked"))

                # Enable pin_streamers via acceptPinOffer
                launcher.acceptPinOffer()
                self.assertFalse(banner.property("visible"))
                self.assertTrue(pin_switch.property("checked"))
            finally:
                window.hide()
                self.app.processEvents()
                del engine
