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


def find_external_tool(name: str) -> str | None:
    filename = name + ".exe" if sys.platform == "win32" and not name.lower().endswith(".exe") else name
    adjacent = program_dir() / "tools" / filename
    if adjacent.is_file():
        return str(adjacent)
    return shutil.which(filename) or shutil.which(name)
