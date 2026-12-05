"""Manual offline UUID recovery smoke with real TwitchDownloaderCLI and FFmpeg.

Run with ``python tests/local_session_recovery_smoke.py``. The fixture and report
live under build/release-{APP_VERSION}/integration. No user archive is consulted.
Use --installation PATH to resolve tools from a staged package folder.
"""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lib import app_paths, chat_recorder, recording_sessions
from lib.app_version import APP_VERSION
from lib.recording_session import RecordingSession
import stream_chat_recorder as core


BASE_UTC = 1_700_000_000.0
DURATION = 4


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(command):
    return subprocess.run(command, check=True, capture_output=True, timeout=30).stdout


def make_media(ffmpeg, output):
    run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=blue:s=640x360:r=30",
         "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100", "-t", str(DURATION),
         "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-f", "mp4", str(output)])


def make_session(catalog, output, raw, parts):
    session = RecordingSession("offline_smoke", output, raw_chat_path=raw, directory=catalog, claim_capture=True)
    for path, start in parts:
        segment = session.begin_segment(path)
        session.update_segment_timing(segment, {"source_anchor": {"video_start_utc": start,
                                                                    "method": "hls_pdt_packet_match"}})
        session.finish_segment(segment, returncode=0)
    session.finish("completed")
    return session


def message(session, identifier, received_at):
    return {"command": "PRIVMSG", "session_id": session.data["session_id"], "sender": "tester",
            "text": identifier, "local_time": received_at,
            "tags": {"id": identifier, "room-id": "1234", "user-id": "12345", "display-name": "Tester"}}


class OfflineRenderProcesses:
    """Run the project's renderer command with the bundled CLI's offline switch."""

    def __init__(self, ffmpeg, directory):
        self.ffmpeg = ffmpeg
        self.directory = directory
        self.comments = []

    def __getattr__(self, name):
        return getattr(subprocess, name)

    def Popen(self, command, *args, **kwargs):
        if len(command) > 1 and command[1] == "chatrender":
            source = Path(command[command.index("-i") + 1])
            data = json.loads(source.read_text(encoding="utf-8"))
            self.comments.append([(item["_id"], item["content_offset_seconds"]) for item in data["comments"]])
            assert command.count("--ffmpeg-path") == 1, command
            assert command[command.index("--ffmpeg-path") + 1] == self.ffmpeg, command
            extra = ["--temp-path", str(self.directory)]
            if "--offline" not in command:
                extra = ["--offline", "true", *extra]
            command = [*command, *extra]
        return subprocess.Popen(command, *args, **kwargs)


def invoke(session_id):
    return core.main_cli(["--process-session-id", str(uuid.UUID(session_id))])


def verify_overlay(ffmpeg, ffprobe, output, first_offset):
    metadata = json.loads(run([ffprobe, "-v", "error", "-show_entries", "format=duration:stream=codec_type",
                               "-of", "json", str(output)]))
    codecs = {stream["codec_type"] for stream in metadata["streams"]}
    duration = float(metadata["format"]["duration"])
    assert codecs == {"audio", "video"} and abs(duration - DURATION) < 0.3, metadata

    def bright_pixels(offset):
        data = run([ffmpeg, "-v", "error", "-ss", str(offset), "-i", str(output), "-an", "-frames:v", "1",
                    "-pix_fmt", "rgb24", "-threads", "1", "-f", "rawvideo", "-"])
        assert len(data) == 640 * 360 * 3
        return sum(red > 100 and green > 100 for red, green in zip(data[0::3], data[1::3]))

    before, after = bright_pixels(0.2), bright_pixels(first_offset + 0.6)
    assert before == 0 and after > 15, (before, after)
    return {"file": output.name, "duration_seconds": duration, "streams": sorted(codecs),
            "bright_pixels_before_message": before, "bright_pixels_after_message": after}


def check_recovery():
    ffmpeg = app_paths.find_external_tool("ffmpeg")
    ffprobe = app_paths.find_external_tool("ffprobe")
    renderer = chat_recorder.get_twitch_downloader_cli_path()
    if not (ffmpeg and ffprobe and renderer):
        raise SystemExit("Install FFmpeg/FFprobe and the bundled TwitchDownloaderCLI before running this smoke")
    integration = ROOT / "build" / f"release-{APP_VERSION}" / "integration"
    integration.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="session-recovery-", dir=integration))
    catalog = folder / "sessions"
    first = folder / "shared_channel_part1.mp4"
    second_target = folder / "shared_channel_part2.mp4"
    second = second_target.with_suffix(".mp4.part")
    foreign = folder / "shared_channel_part3.mp4"
    raw = folder / "shared_channel_chat.raw.jsonl"
    other_raw = folder / "shared_channel_other_chat.raw.jsonl"
    make_media(ffmpeg, first)
    shutil.copyfile(first, second)
    shutil.copyfile(first, foreign)
    session = make_session(catalog, folder / "shared_channel.mp4", raw,
                           [(first, BASE_UTC), (second_target, BASE_UTC + 12)])
    other = make_session(catalog, foreign, other_raw, [(foreign, BASE_UTC)])
    foreign_message = message(other, "foreign-uuid", BASE_UTC + 1.0)
    records = [message(session, "part-one", BASE_UTC + 0.8),
               foreign_message,
               message(session, "at-first-end", BASE_UTC + DURATION),
               message(session, "part-two", BASE_UTC + 13.4),
               message(session, "after-both", BASE_UTC + 17)]
    raw.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    other_raw.write_text(json.dumps(foreign_message) + "\n", encoding="utf-8")
    original_hashes = {path: sha256(path) for path in (first, second, foreign, raw, other_raw,
                        Path(session.journal_path), Path(other.journal_path))}
    render_cache = folder / "renderer-cache"
    render_cache.mkdir()
    processes = OfflineRenderProcesses(ffmpeg, render_cache)
    session_id = session.data["session_id"]

    with patch.object(recording_sessions, "get_session_directory", return_value=str(catalog)), \
            patch.object(chat_recorder, "subprocess", processes), \
            patch.object(chat_recorder, "get_7tv_zero_width_emotes", return_value=set()), \
            patch.object(core, "get_twitch_user_info", return_value=(1234, "offline_smoke")), \
            patch.object(core, "get_configured_proxy", return_value=None), \
            patch.object(core, "DEFAULT_CHAT_DELAY_SECONDS", 0), \
            patch.object(core, "load_chat_position", return_value={"x": 48, "y": 48, "width": 720, "height": 810,
                                                                 "font_size": 54, "opacity": 0}):
        assert invoke(session_id) == 0, folder
        recovered = recording_sessions.get_session(session_id)["recovery"]
        assert recovered["status"] == "recovered", recovered
        assert [Path(part["media_path"]) for part in recovered["parts"]] == [first, second], recovered
        assert processes.comments == [[("part-one", 0.8)], [("part-two", 1.4)]], processes.comments
        outputs = [Path(part["output_path"]) for part in recovered["parts"]]
        playback = [verify_overlay(ffmpeg, ffprobe, output, offset)
                    for output, offset in zip(outputs, (0.8, 1.4))]
        previous = {path: sha256(path) for path in outputs}
        with patch.object(chat_recorder, "get_twitch_downloader_cli_path", return_value=None):
            assert invoke(session_id) == 1, folder
        failed = recording_sessions.get_session(session_id)["recovery"]
        assert failed["status"] == "error" and len(failed["parts"]) == 2, failed
        assert recording_sessions.get_session(other.data["session_id"])["recovery"] is None

    assert all(sha256(path) == digest for path, digest in {**original_hashes, **previous}.items())
    assert not list(folder.glob(".stream-chat-*")), folder
    report = {"passed": True, "scope": "synthetic AV; offline TwitchDownloaderCLI and FFmpeg; UUID CLI",
              "directory": str(folder), "session_id": session_id, "expected_chat_offsets": processes.comments,
              "playback": playback, "foreign_session_untouched": True, "originals_unchanged": True,
              "failed_retry_preserved_outputs": True, "explicit_renderer_ffmpeg": True,
              "core_source_sha256": sha256(ROOT / "stream_chat_recorder.py")}
    (integration / "local-session-recovery-results.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installation", type=Path, help="Path to a staged installation with a tools directory.")
    args = parser.parse_args()
    if args.installation:
        installation = args.installation.resolve()
        suffix = ".exe" if sys.platform == "win32" else ""
        for name in ("ffmpeg", "ffprobe", "TwitchDownloaderCLI"):
            if not (installation / "tools" / f"{name}{suffix}").is_file():
                parser.error(f"{name}{suffix} is missing from the staged installation's tools directory")
        with patch.object(app_paths, "program_dir", return_value=installation):
            check_recovery()
    else:
        check_recovery()


if __name__ == "__main__":
    main()
