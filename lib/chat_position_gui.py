"""Per-channel chat layout settings and the optional Qt editor entry point."""

from lib.i18n import tr

from contextlib import contextmanager
import json
import logging
import os
import sys

from lib.app_paths import config_path


DEFAULT_POSITION = {
    "x": 1520,
    "y": 40,
    "width": 380,
    "height": 720,
    "opacity": 75,
    "font_size": 13,
    "layout": "overlay",
    "priority": "Normal",
    "outline": True
}

PRIORITIES = ("Low", "Normal", "High", "Extra High")
DEFAULT_PRIORITY = "Normal"
_IDLE_ALIASES = ("idle", "минимальный", "минимал")
PRIORITY_LABELS = {
    "Low": "Низкий",
    "Normal": "Обычный",
    "High": "Высокий",
    "Extra High": "Очень высокий",
}
PRIORITY_HELP = (
    "Приоритет процесса CPU в Windows при рендере чата (TwitchDownloader) и сведении видео (FFmpeg):\n\n"
    "• Низкий — при конкуренции за процессорное время даёт преимущество задачам с обычным приоритетом;\n"
    "• Обычный — стандартный приоритет Windows (рекомендуется);\n"
    "• Высокий / Очень высокий — при конкуренции за процессорное время даёт преимущество обработке. "
    "Прирост скорости зависит от нагрузки."
)


def normalize_priority(value: str | None, fallback: str | None = DEFAULT_PRIORITY) -> str | None:
    """Normalize English or Russian priority name to standard PRIORITIES string."""
    text = str(value or "").strip().lower()
    if not text or text == "default":
        return fallback
    for p in PRIORITIES:
        if p.lower() == text:
            return p
    for p, label in PRIORITY_LABELS.items():
        if label.lower() == text:
            return p
    if text in _IDLE_ALIASES:
        return "Low"
    if text in ("максимальный", "extra_high", "очень высокий", "очень_высокий"):
        return "Extra High"
    return fallback


def get_default_priority() -> str:
    """Return default CPU priority from gui_settings.json or 'Normal'."""
    from stream_chat_recorder_gui import load_gui_settings

    try:
        return normalize_priority(load_gui_settings().get("default_priority"))
    except OSError:
        return DEFAULT_PRIORITY


def set_default_priority(priority: str) -> str:
    """Save default CPU priority into gui_settings.json and return canonical name."""
    from stream_chat_recorder_gui import save_gui_settings

    canonical = normalize_priority(priority, DEFAULT_PRIORITY)
    save_gui_settings({"default_priority": canonical})
    return canonical


def apply_default_priority_to_all(priority: str | None = None) -> int:
    """Apply priority across all saved streamers in chat_positions.json."""
    from stream_chat_recorder_gui import _write_settings_json

    canonical = normalize_priority(priority, None) or get_default_priority()
    with _locked_positions() as cfg_file:
        data = _read_positions(cfg_file)
        profiles = [profile for channel, profile in data.items() if channel != "default"]
        if any(not isinstance(profile, dict) for profile in profiles):
            raise ValueError(tr("В файле настроек чата есть некорректные профили."))
        for profile in profiles:
            profile["priority"] = canonical
        if profiles:
            _write_settings_json(cfg_file, data)
        return len(profiles)


def get_positions_config_path() -> str:
    path = config_path("chat_positions.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)


def _read_positions(cfg_file):
    try:
        with open(cfg_file, encoding="utf-8") as stream:
            data = json.load(stream)
    except FileNotFoundError:
        if os.path.lexists(cfg_file):
            raise OSError(tr("Не удалось прочитать файл настроек чата."))
        return {}
    except (ValueError, RecursionError) as error:
        raise ValueError(tr("Не удалось прочитать файл настроек чата.")) from error
    if not isinstance(data, dict):
        raise ValueError(tr("Неверный формат файла настроек чата."))
    return data


@contextmanager
def _locked_positions():
    from PySide6.QtCore import QLockFile

    cfg_file = get_positions_config_path()
    lock = QLockFile(cfg_file + ".lock")
    if not lock.tryLock(0):
        raise OSError(tr("Не удалось открыть настройки чата для записи. Повтори попытку."))
    try:
        yield cfg_file
    finally:
        lock.unlock()


def load_chat_position(channel_name, *, resolve_priority=True):
    """Load a channel layout and optionally resolve its inherited priority."""
    channel_name = channel_name.lower().lstrip("#") if channel_name else "default"
    data = load_all_chat_positions()
    profiles = data or {}
    saved = profiles.get(channel_name)
    position = dict(DEFAULT_POSITION)
    for layout in (profiles.get("default"), saved):
        if isinstance(layout, dict):
            position.update(layout)

    raw = saved.get("priority") if isinstance(saved, dict) else None
    if isinstance(raw, str) and raw.strip().lower() in _IDLE_ALIASES:
        priority = "Idle"
    else:
        priority = normalize_priority(raw, None)
    if priority is None and resolve_priority:
        priority = get_default_priority()
    position["priority"] = priority
    position["record_chat"] = streamer_chat_preference(data, channel_name)
    return position


def load_all_chat_positions() -> dict | None:
    """Load chat profiles, distinguishing an unreadable file from an empty one."""
    try:
        return _read_positions(get_positions_config_path())
    except (OSError, ValueError):
        return None


def streamer_chat_preference(data: dict | None, channel_name: str) -> bool:
    """Resolve the channel override and the optional default profile."""
    if data is None:
        return False
    clean = channel_name.lower().lstrip("#")
    for profile in (data.get(clean), data.get("default")):
        if isinstance(profile, dict) and "record_chat" in profile:
            return profile["record_chat"] is True
    return True


def is_streamer_chat_enabled(channel_name: str) -> bool:
    """Check if Twitch chat capture is enabled for a specific streamer."""
    if not channel_name:
        return True
    return streamer_chat_preference(load_all_chat_positions(), channel_name)


def set_streamer_chat_enabled(channel_name: str, enabled: bool) -> bool:
    """Save whether chat recording is enabled for this streamer."""
    save_chat_position(channel_name, {"record_chat": bool(enabled)})
    return bool(enabled)


def toggle_streamer_chat_enabled(channel_name: str) -> bool:
    """Read and toggle the preference under the same lock as editor saves."""
    with _edit_profile(channel_name) as (data, saved):
        enabled = not streamer_chat_preference(data, channel_name)
        saved["record_chat"] = enabled
    return enabled


@contextmanager
def _edit_profile(channel_name):
    from stream_chat_recorder_gui import _write_settings_json

    channel_name = channel_name.lower().lstrip("#") if channel_name else "default"
    with _locked_positions() as cfg_file:
        data = _read_positions(cfg_file)
        saved = data.get(channel_name, {})
        if not isinstance(saved, dict):
            raise ValueError(tr("В файле настроек чата есть некорректный профиль."))
        yield data, saved
        data[channel_name] = saved
        _write_settings_json(cfg_file, data)


def save_chat_position(channel_name, pos_dict):
    """Merge an editor update, removing the explicit priority if set to None."""
    with _edit_profile(channel_name) as (_, saved):
        saved.update(pos_dict)
        if "priority" in pos_dict and pos_dict["priority"] is None:
            saved.pop("priority")


def prompt_chat_position_gui(channel_name, background_frame_path=None):
    """Open the editor and return the saved layout or its original settings."""
    try:
        if __package__:
            from .chat_position_editor import edit_chat_position
        else:
            from chat_position_editor import edit_chat_position
    except ImportError as exc:
        logging.getLogger(__name__).warning("Qt chat editor unavailable: %s", exc)
        return load_chat_position(channel_name)

    return edit_chat_position(channel_name, background_frame_path)


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    channel = sys.argv[1] if len(sys.argv) > 1 else ""
    preview = sys.argv[2] if len(sys.argv) > 2 else None
    prompt_chat_position_gui(channel, preview)
