"""Verify Windows activation with isolated application directories."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from lib.windows_gui_instance import WindowsGuiInstance


@unittest.skipUnless(sys.platform == "win32", "Windows kernel objects are required")
class WindowsGuiInstanceTests(unittest.TestCase):
    def test_second_process_can_restore_the_primary_only_on_normal_launch(self):
        with tempfile.TemporaryDirectory() as directory:
            primary = WindowsGuiInstance(directory, activate_existing=True)
            self.addCleanup(primary.close)
            self.assertTrue(primary.is_primary)
            self.assertFalse(primary.take_activation())

            code = (
                "import sys\n"
                "from lib.windows_gui_instance import WindowsGuiInstance\n"
                "instance = WindowsGuiInstance(sys.argv[1], activate_existing=sys.argv[2] == 'open')\n"
                "print(instance.is_primary)\n"
                "instance.close()\n"
            )
            for mode in ("tray", "open"):
                with self.subTest(mode=mode):
                    duplicate = subprocess.run(
                        [sys.executable, "-c", code, directory, mode],
                        cwd=Path(__file__).resolve().parents[1], check=True, capture_output=True,
                        text=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                    self.assertEqual(duplicate.stdout.strip(), "False")
                    self.assertEqual(primary.take_activation(), mode == "open")
                    self.assertFalse(primary.take_activation())

            primary.close()
            replacement = WindowsGuiInstance(directory, activate_existing=True)
            self.addCleanup(replacement.close)
            self.assertTrue(replacement.is_primary)

    def test_directories_are_independent(self):
        with tempfile.TemporaryDirectory() as first_dir, tempfile.TemporaryDirectory() as second_dir:
            for directory in (first_dir, second_dir):
                instance = WindowsGuiInstance(directory, activate_existing=True)
                self.addCleanup(instance.close)
                self.assertTrue(instance.is_primary)

    def test_win32_unavailable_leaves_normal_launch_available(self):
        with patch("lib.windows_gui_instance._kernel_api", side_effect=OSError):
            instance = WindowsGuiInstance("unused", activate_existing=True)
        self.assertTrue(instance.is_primary)
        self.assertFalse(instance.take_activation())
        instance.close()
