"""Desktop entry point and internal worker dispatch."""

from lib.i18n import tr

import json
import os
from pathlib import Path
import sys
import tempfile

from lib.recording_quality import DEFAULT_RECORDING_QUALITY

from lib.app_paths import config_path, program_dir, resource_path
from lib.i18n import ui_language


def _write_settings_json(path: str, data: dict, indent: int = 2):
    """Replace settings only after a complete write in the same directory."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory,
                                         suffix=".tmp", delete=False) as stream:
            temporary = stream.name
            json.dump(data, stream, indent=indent, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.remove(temporary)


def get_changelog_path() -> str:
    return str(resource_path("CHANGELOG.ru.md" if ui_language() == "ru" else "CHANGELOG.md"))


def load_changelog_text() -> str:
    try:
        return Path(get_changelog_path()).read_text(encoding="utf-8")
    except OSError:
        return ""


def get_gui_config_path() -> str:
    """Определяет постоянный путь к файлу настроек интерфейса gui_settings.json."""
    path = config_path("gui_settings.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)


def load_gui_settings(*, strict=False) -> dict:
    """Загружает сохранённые настройки интерфейса."""
    defaults = {
        "record_chat": True,
        "direct_recording": False,
        "recording_quality": DEFAULT_RECORDING_QUALITY,
        "live_notifications": True,
        "process_notifications": True,
        "live_sound": True,
        "hide_to_tray": True,
        "default_priority": "Normal",
        "pin_streamers": False,
        "pin_prompt_dismissed": False,
        "delete_source_after_chat": False,
        "cleanup_recording_artifacts": False,
    }
    p = get_gui_config_path()
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError(tr("Неверный формат файла настроек интерфейса."))
        defaults.update(data)
    except FileNotFoundError:
        if strict and os.path.lexists(p):
            raise
    except (OSError, ValueError, RecursionError) as error:
        if strict:
            raise ValueError(tr("Не удалось прочитать файл настроек интерфейса.")) from error
    return defaults


def save_gui_settings(data: dict):
    """Сохраняет настройки интерфейса в постоянный конфигурационный файл."""
    settings = load_gui_settings(strict=True)
    settings.update(data)
    _write_settings_json(get_gui_config_path(), settings)


def _restore_cli_output_streams():
    """Windowed EXEs still need UTF-8 output when launched with redirected pipes."""
    for name, std_id in (("stdout", -11), ("stderr", -12)):
        existing_stream = getattr(sys, name)
        if existing_stream is not None:
            reconfigure = getattr(existing_stream, "reconfigure", None)
            if reconfigure is not None:
                reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
            continue
        stream = None
        if sys.platform == "win32":
            try:
                import ctypes
                import msvcrt
                from ctypes import wintypes
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
                kernel32.GetStdHandle.restype = wintypes.HANDLE
                kernel32.GetCurrentProcess.restype = wintypes.HANDLE
                kernel32.DuplicateHandle.argtypes = [wintypes.HANDLE, wintypes.HANDLE,
                    wintypes.HANDLE, ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD,
                    wintypes.BOOL, wintypes.DWORD]
                kernel32.DuplicateHandle.restype = wintypes.BOOL
                handle = kernel32.GetStdHandle(std_id & 0xFFFFFFFF)
                current = kernel32.GetCurrentProcess()
                duplicate = wintypes.HANDLE()
                if handle and handle != wintypes.HANDLE(-1).value and kernel32.DuplicateHandle(
                        current, handle, current, ctypes.byref(duplicate), 0, False, 2):
                    fd = msvcrt.open_osfhandle(duplicate.value, os.O_WRONLY | os.O_BINARY)
                    stream = os.fdopen(fd, "w", encoding="utf-8", errors="replace", buffering=1)
            except (OSError, ValueError):
                pass
        setattr(sys, name, stream or open(os.devnull, "w", encoding="utf-8"))


def main():
    _restore_cli_output_streams()
    args = sys.argv[1:]
    if args and args[0] == "--chat-gui":
        from lib.chat_position_gui import prompt_chat_position_gui
        channel = args[1] if len(args) > 1 else ""
        frame = args[2] if len(args) > 2 else None
        prompt_chat_position_gui(channel, frame)
        return
    start_in_tray = args == ["--tray"]
    if args and not start_in_tray and args[0] not in ("--gui", "-g"):
        from stream_chat_recorder import main_cli
        return main_cli()

    from lib.qt_launcher import run_launcher
    return run_launcher(program_dir(), start_in_tray=start_in_tray)


if __name__ == "__main__":
    raise SystemExit(main())
