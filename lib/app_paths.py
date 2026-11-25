"""Stable user data and read-only program resources for each installation."""

import json
import os
from pathlib import Path
import shutil
import sys


APP_NAME = "Stream & Chat Recorder"
APP_ID = "StreamChatRecorder"
DATA_DIR_ENV = "STREAMCHATRECORDER_DATA_DIR"
DOWNLOAD_DIR_ENV = "STREAMCHATRECORDER_DOWNLOAD_DIR"
AUTO_TOOLS_ENV = "STREAMCHATRECORDER_AUTO_TOOLS"
TOOL_DOWNLOADS_ENV = "STREAMCHATRECORDER_TOOL_DOWNLOADS"
BOOTSTRAP_EXE_ENV = "STREAMCHATRECORDER_BOOTSTRAP_EXE"
RECORDING_TOOLS = ("yt-dlp", "ffmpeg", "ffprobe")
CHAT_RENDERING_TOOLS = ("ffmpeg", "ffprobe", "TwitchDownloaderCLI")
ALL_MANAGED_TOOLS = tuple(dict.fromkeys(RECORDING_TOOLS + CHAT_RENDERING_TOOLS))


def program_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def resource_path(*parts) -> Path:
    return Path(getattr(sys, "_MEIPASS", program_dir())).joinpath(*parts)


def data_dir() -> Path:
    override = os.environ.get(DATA_DIR_ENV)
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    else:
        base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / APP_ID


def config_path(name: str) -> Path:
    return data_dir() / "config" / name


def default_recording_directory() -> Path:
    selected = os.environ.get(DOWNLOAD_DIR_ENV)
    if not selected:
        try:
            settings = json.loads(config_path("settings.json").read_text(encoding="utf-8"))
            if isinstance(settings, dict) and isinstance(settings.get("DEFAULT_DIRECTORY"), str):
                selected = settings["DEFAULT_DIRECTORY"]
        except (OSError, ValueError, RecursionError):
            pass
    return Path(selected).expanduser().resolve() if selected else Path.home() / "Downloads"


def launcher_executable() -> Path:
    """Use the downloaded launcher for autostart, even from its extracted runtime."""
    bootstrap = os.environ.get(BOOTSTRAP_EXE_ENV)
    if bootstrap:
        path = Path(bootstrap)
        if path.is_absolute() and path.is_file():
            return path
    return Path(sys.executable)


def automatic_tools_enabled() -> bool:
    default = "1" if getattr(sys, "frozen", False) else "0"
    return sys.platform == "win32" and os.environ.get(AUTO_TOOLS_ENV, default) == "1"


def find_external_tool(name: str) -> str | None:
    filename = name + ".exe" if sys.platform == "win32" and not name.lower().endswith(".exe") else name
    adjacent = program_dir() / "tools" / filename
    if adjacent.is_file():
        return str(adjacent)
    if os.environ.get(BOOTSTRAP_EXE_ENV):
        adjacent = launcher_executable().parent / "tools" / filename
        if adjacent.is_file():
            return str(adjacent)
    if automatic_tools_enabled():
        # cached_tool returns None for names outside the managed release tools.
        from lib.tool_setup import cached_tool

        path = cached_tool(name)
        if path is not None:
            return path
    return shutil.which(filename) or shutil.which(name)
