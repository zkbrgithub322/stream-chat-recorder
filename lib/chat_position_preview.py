"""Load preview frames without reading or modifying the recording journals."""

import json
import os
import re
import subprocess
import time
import urllib.request
from io import BytesIO
from pathlib import Path

from PIL import Image

from lib.app_paths import find_external_tool
from lib.i18n import tr

if __package__:
    from .chat_position_gui import get_positions_config_path
    from .twitch_user_service import get_streamer_download_dir
else:
    from chat_position_gui import get_positions_config_path
    from twitch_user_service import get_streamer_download_dir


VIDEO_SUFFIXES = {".mp4", ".mkv", ".ts", ".webm", ".mov"}
MAX_IMAGE_BYTES = 24 * 1024 * 1024


def decode_frame(source):
    """Decode and shrink a preview in the worker before handing it to Qt."""
    try:
        with Image.open(source) as image:
            image.thumbnail((1920, 1080), Image.Resampling.LANCZOS)
            image = image.convert("RGB")
            return image.width, image.height, image.tobytes()
    except (OSError, Image.DecompressionBombError):
        return None


def read_local_frame(path):
    path = Path(path)
    if path.suffix.lower() not in VIDEO_SUFFIXES:
        return decode_frame(path)

    command = [
        find_external_tool("ffmpeg") or "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
        "-ss", "2", "-i", str(path), "-frames:v", "1",
        "-vf", "scale=1920:1080:force_original_aspect_ratio=decrease",
        "-c:v", "png", "-threads", "1", "-f", "image2pipe", "pipe:1",
    ]
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        output = subprocess.run(command, capture_output=True, timeout=8, check=True, creationflags=flags)
    except (OSError, subprocess.SubprocessError):
        return None
    if not output.stdout:
        # Very short videos may have no frame at two seconds.
        del command[5:7]
        try:
            output = subprocess.run(command, capture_output=True, timeout=8, check=True, creationflags=flags)
        except (OSError, subprocess.SubprocessError):
            return None

    return decode_frame(BytesIO(output.stdout))


def _live_frame(login):
    url = (f"https://static-cdn.jtvnw.net/previews-ttv/live_user_{login}-1920x1080.jpg"
           f"?t={int(time.time())}")
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(request, timeout=4) as response:
            content = response.read(MAX_IMAGE_BYTES + 1)
    except (OSError, ValueError):
        return None
    # Twitch serves a small, generic image for an offline channel.
    if not 5000 < len(content) <= MAX_IMAGE_BYTES:
        return None
    return decode_frame(BytesIO(content))


def _latest_local_videos(login):
    positions = Path(get_positions_config_path())
    try:
        with positions.with_name("settings.json").open(encoding="utf-8") as stream:
            default = json.load(stream).get("DEFAULT_DIRECTORY")
    except (OSError, AttributeError, ValueError):
        default = None
    custom = get_streamer_download_dir(login)
    folders = dict.fromkeys([
        *(Path(path).expanduser() for path in (custom, default) if isinstance(path, str) and path),
        Path.home() / "Downloads",
        Path.home() / "Videos",
    ])
    media = []
    for folder in folders:
        try:
            for candidate in folder.iterdir():
                name = candidate.stem.lower()
                if (candidate.suffix.lower() in VIDEO_SUFFIXES
                        and name.startswith((login + " ", login + "_", login + "-"))
                        and "_chat" not in name and candidate.is_file()):
                    media.append((candidate.stat().st_mtime, candidate))
        except OSError:
            continue
    return [path for _, path in sorted(media, reverse=True)]


def get_stream_preview(login):
    """Return decoded pixels and a status label, using the latest local video as fallback."""
    if not re.fullmatch(r"[a-z0-9_]{1,25}", login):
        return None, tr("Укажите канал для загрузки кадра")
    frame = _live_frame(login)
    if frame:
        return frame, tr("Кадр эфира")
    for path in _latest_local_videos(login)[:2]:
        frame = read_local_frame(path)
        if frame:
            return frame, tr("Кадр предыдущей записи")
    return None, tr("Кадр недоступен. Можно открыть изображение или видео.")
