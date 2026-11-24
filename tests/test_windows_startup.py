"""Exercise autostart without touching the account's real registry."""

import unittest
from unittest.mock import MagicMock, patch

from lib import windows_startup


class WindowsStartupTests(unittest.TestCase):
    def setUp(self):
        self.registry = MagicMock()
        registry_patch = patch.object(windows_startup, "winreg", self.registry)
        self.addCleanup(registry_patch.stop)
        registry_patch.start()

    def test_enabling_quotes_executable_and_script_in_current_user_entry(self):
        executable = r"C:\Program Files\Python\pythonw.exe"
        script = r"C:\Users\SampleUser\Мои проекты\stream_chat_recorder_gui.py"

        windows_startup.set_autostart(True, argv=[executable, script, "--tray"])

        self.registry.CreateKeyEx.assert_called_once_with(
            self.registry.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run",
            0, self.registry.KEY_SET_VALUE,
        )
        key = self.registry.CreateKeyEx.return_value.__enter__.return_value
        self.registry.SetValueEx.assert_called_once_with(
            key, "StreamChatRecorder", 0, self.registry.REG_SZ, f'"{executable}" "{script}" --tray',
        )

    def test_missing_entry_is_disabled_and_can_be_removed_repeatedly(self):
        self.registry.QueryValueEx.side_effect = FileNotFoundError
        self.registry.DeleteValue.side_effect = FileNotFoundError

        self.assertFalse(windows_startup.is_autostart_enabled())
        windows_startup.set_autostart(False)

        key = self.registry.OpenKey.return_value.__enter__.return_value
        self.registry.DeleteValue.assert_called_once_with(key, "StreamChatRecorder")
        self.registry.CreateKeyEx.assert_not_called()

    def test_registration_reports_nonempty_command_and_propagates_access_errors(self):
        self.registry.QueryValueEx.return_value = (r"C:\Apps\StreamChatRecorder.exe --tray", self.registry.REG_SZ)
        self.assertTrue(windows_startup.is_autostart_enabled())
        self.registry.OpenKey.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            windows_startup.set_autostart(False)

    def test_rejects_unsafe_or_oversized_command_before_registry_access(self):
        commands = (["StreamChatRecorder.exe", "--tray"], ["C:\\" + "x" * 250 + ".exe", "--tray"])
        for command in commands:
            with self.subTest(command=command), self.assertRaises(ValueError):
                windows_startup.set_autostart(True, argv=command)
        self.registry.CreateKeyEx.assert_not_called()
