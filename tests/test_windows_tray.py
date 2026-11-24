"""Offline tests for the launcher tray adapter."""

import sys
import threading
import unittest
from unittest.mock import MagicMock, Mock, patch

from lib.windows_tray import WindowsTray, _shell_text, set_windows_app_identity


class TrayIconStub:
    def __init__(self, show_fails=False):
        self._visible = False
        self._show_fails = show_fails
        self._closed = threading.Event()
        self.notify = Mock(return_value=True)

    @property
    def visible(self):
        return self._visible

    @visible.setter
    def visible(self, value):
        if self._show_fails:
            raise OSError("shell unavailable")
        self._visible = value

    def run(self, setup):
        setup(self)
        self._closed.wait(timeout=3)

    def stop(self):
        self._closed.set()


class WindowsTrayTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows notification registration")
    def test_registers_display_name_under_public_notification_identity(self):
        import winreg

        key = MagicMock()
        shell = Mock(return_value=0)
        with patch.object(winreg, "CreateKeyEx", return_value=key) as open_key, \
                patch.object(winreg, "QueryValueEx", side_effect=[FileNotFoundError(), ("Stream & Chat Recorder", winreg.REG_EXPAND_SZ)]), \
                patch.object(winreg, "SetValueEx") as set_value, \
                patch("lib.windows_tray.ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID", shell):
            set_windows_app_identity()
            set_windows_app_identity()
        app_id = "StreamChatRecorder.Desktop"
        self.assertEqual(open_key.call_args.args[:2], (winreg.HKEY_CURRENT_USER, rf"Software\Classes\AppUserModelId\{app_id}"))
        set_value.assert_called_once_with(key.__enter__.return_value, "DisplayName", 0, winreg.REG_EXPAND_SZ, "Stream & Chat Recorder")
        shell.assert_called_with(app_id)

    def test_native_actions_are_dispatched_and_notify_reuses_icon(self):
        native_icon = TrayIconStub()
        dispatch, on_open, on_exit = Mock(), Mock(), Mock()
        tray = WindowsTray("icon.png", dispatch, on_open, on_exit)
        with patch("lib.windows_tray.sys.platform", "win32"), patch(
            "lib.windows_tray._create_icon", return_value=native_icon
        ) as create:
            self.addCleanup(tray.stop)
            self.assertTrue(tray.start())
            self.assertTrue(tray.notify("В эфире", "Название стрима"))
            create.assert_called_once()
            _, open_action, exit_action = create.call_args.args
            open_action()
            dispatch.assert_called_once_with(on_open)
            exit_action()
            dispatch.assert_called_with(on_exit)
            native_icon.notify.assert_called_once_with("Название стрима", "В эфире")
            tray.stop()
            self.assertEqual(dispatch.call_count, 2)

    def test_start_fails_when_native_icon_cannot_be_registered(self):
        native_icon = TrayIconStub(show_fails=True)
        tray = WindowsTray("icon.png", Mock(), Mock(), Mock())
        with patch("lib.windows_tray.sys.platform", "win32"), patch(
            "lib.windows_tray._create_icon", return_value=native_icon
        ), self.assertLogs("lib.windows_tray", level="WARNING"):
            self.assertFalse(tray.start())
            self.assertTrue(native_icon._closed.wait(timeout=1))

    def test_shell_text_preserves_surrogate_pairs_and_terminator(self):
        self.assertEqual(_shell_text("x" * 62 + "🚀!", 64), "x" * 62)
        self.assertEqual(_shell_text("x" * 61 + "🚀!", 64), "x" * 61 + "🚀")
        self.assertEqual(_shell_text("text\0ignored", 64), "text")
