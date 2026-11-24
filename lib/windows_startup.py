"""Register the launcher for the current user's Windows sign-in."""

from lib.i18n import tr

import ntpath
import subprocess
from typing import Sequence

try:
    import winreg
except ImportError:
    winreg = None


_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_VALUE_NAME = "StreamChatRecorder"


def is_autostart_enabled() -> bool:
    """Report whether the launcher is registered in the user's Run key."""
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_QUERY_VALUE) as key:
            value, value_type = winreg.QueryValueEx(key, _VALUE_NAME)
    except FileNotFoundError:
        return False
    return value_type in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) and bool(value.strip())


def set_autostart(enabled: bool, *, argv: Sequence[str] = ()) -> None:
    """Register an absolute launch command or remove this application's entry."""
    if winreg is None:
        raise OSError(tr("Автозагрузка доступна только в Windows."))
    if enabled:
        if not argv or not ntpath.isabs(argv[0]):
            raise ValueError(tr("Для автозагрузки нужен абсолютный путь к программе."))
        command = subprocess.list2cmdline(argv)
        if len(command.encode("utf-16-le")) > 520:
            raise ValueError(tr("Команда автозагрузки превышает лимит Windows в 260 символов."))
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, _VALUE_NAME, 0, winreg.REG_SZ, command)
        return

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, _VALUE_NAME)
    except FileNotFoundError:
        pass
