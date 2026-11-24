"""Manual loopback HLS integration; excluded from normal unittest discovery.

Requirements: ffmpeg/ffprobe on PATH; Python packages yt-dlp and psutil.
Run from any directory with the project's Python interpreter:
    python tests/local_hls_smoke.py
    python tests/local_hls_smoke.py --finite-only
    python tests/local_hls_smoke.py --stalled-only
    python tests/local_hls_smoke.py --direct-only

Generates synthetic AV and serves it only on 127.0.0.1. The actual recording
functions run without application startup, user configuration, Twitch, or raw chat. Results and retained media go to
build/release-{APP_VERSION}/integration. Cleanup targets only descendants
observed beneath this private harness, guarded against PID reuse.
"""
import argparse
import contextlib
import functools
import hashlib
import http.server
import importlib.util
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from unittest.mock import patch

import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lib.app_version import APP_VERSION
import stream_chat_recorder as recording

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


def owned_alive(observed):
    alive = []
    for pid, created in list(observed.items()):
        try:
            process = psutil.Process(pid)
            if process.create_time() == created:
                alive.append(process)
        except psutil.NoSuchProcess:
            pass
    return alive


def stop_owned(observed):
    """Never enumerate or terminate unrelated application processes."""
    for process in reversed(owned_alive(observed)):
        try:
            process.terminate()
        except psutil.NoSuchProcess:
            pass
    _, remaining = psutil.wait_procs(owned_alive(observed), timeout=3)
    for process in remaining:
        try:
            process.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(remaining, timeout=3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--finite-only", action="store_true")
    selection.add_argument("--stalled-only", action="store_true")
    selection.add_argument("--direct-only", action="store_true")
    args = parser.parse_args()
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe or importlib.util.find_spec("yt_dlp") is None:
        parser.error("Install ffmpeg/ffprobe and yt-dlp before running this manual smoke test")
    scenarios = ("direct",) if args.direct_only else ("finite",) if args.finite_only else (
        ("stalled",) if args.stalled_only else ("finite", "stalled", "direct"))
    directory = ROOT / "build" / ("release-" + APP_VERSION) / "integration"
    media = directory / "media"
    media.mkdir(parents=True, exist_ok=True)
    source = (ROOT / "stream_chat_recorder.py").read_bytes()
    source_hash = hashlib.sha256(source).hexdigest()
    events = []
    results = {"scope": "loopback HTTP only; synthetic AV; actual core/yt-dlp/FFmpeg",
               "core_source_sha256": source_hash, "last_run_scenarios": list(scenarios)}
    result_path = directory / "local-hls-results.json"
    if result_path.exists():
        prior = json.loads(result_path.read_text(encoding="utf-8"))
        for key in ("finite", "stalled", "direct"):
            if key in prior:
                results[key] = prior[key]
    observed, monitor_stop = {}, threading.Event()

    def monitor():
        while not monitor_stop.wait(0.05):
            for child in psutil.Process().children(recursive=True):
                try:
                    observed[child.pid] = child.create_time()
                except psutil.NoSuchProcess:
                    pass

    monitor_thread = threading.Thread(target=monitor, daemon=True)
    monitor_thread.start()

    server = server_thread = None

    def capture_retry(*args, **kwargs):
        events.append({
            "arguments": [str(value) for value in args],
            "kwargs": {key: str(value) for key, value in kwargs.items()},
        })
    try:
        finite_manifest = media / "finite.m3u8"
        subprocess.run([
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=10",
            "-f", "lavfi", "-i", "sine=frequency=500:sample_rate=48000",
            "-t", "10", "-c:v", "libx264", "-preset", "ultrafast", "-g", "20", "-sc_threshold", "0",
            "-c:a", "aac", "-b:a", "96k", "-f", "hls", "-hls_time", "2", "-hls_list_size", "0",
            "-hls_playlist_type", "vod", "-hls_segment_filename", str(media / "segment_%03d.ts"), str(finite_manifest),
        ], check=True, timeout=30, creationflags=NO_WINDOW)
        live = finite_manifest.read_text(encoding="utf-8").replace("#EXT-X-ENDLIST\n", "").replace("#EXT-X-PLAYLIST-TYPE:VOD\n", "")
        (media / "stalled.m3u8").write_text(live, encoding="utf-8")
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(media)))
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        for name in scenarios:
            output = directory / (name + "_" + str(time.time_ns()) + ".mp4")
            manifest = "stalled" if name == "direct" else name
            command = [sys.executable, "-m", "yt_dlp", "--force-generic-extractor",
                       "--ignore-config", "--downloader", "ffmpeg", "--hls-use-mpegts", "--no-warnings", "--proxy", "",
                       "--socket-timeout", "3", "--retries", "0", "--fragment-retries", "0",
                       "-o", str(output), f"http://127.0.0.1:{server.server_port}/{manifest}.m3u8"]
            deadline_exceeded = threading.Event()
            session_id = uuid.uuid4().hex if name == "direct" else None
            stop_monitor = threading.Event()
            stop_flag = Path(tempfile.gettempdir()) / f"stop_{session_id}.flag" if session_id else None
            proxy_socket = stop_thread = None
            if name == "direct":
                # Reserve a local port without listening. No requests leave loopback.
                proxy_socket = socket.socket()
                proxy_socket.bind(("127.0.0.1", 0))
                proxy = proxy_socket.getsockname()
                command[command.index("--proxy") + 1] = f"http://{proxy[0]}:{proxy[1]}"

                def stop_after_media():
                    partial = Path(str(output) + ".part")
                    while not stop_monitor.wait(0.1):
                        try:
                            if partial.stat().st_size >= 100000:
                                stop_flag.touch()
                                return
                        except FileNotFoundError:
                            pass

                stop_thread = threading.Thread(target=stop_after_media, daemon=True)
                stop_thread.start()

            def deadline_stop():
                deadline_exceeded.set()
                stop_owned(observed)

            timer = threading.Timer(70, deadline_stop)
            timer.daemon = True
            timer.start()
            started = time.monotonic()
            log_path = directory / (name + "-core.log")
            try:
                with (
                    log_path.open("w", encoding="utf-8") as log,
                    contextlib.redirect_stdout(log),
                    patch.multiple(
                        recording,
                        recording_runtime=None,
                        get_ffmpeg_path=lambda: ffmpeg,
                        get_ffprobe_path=lambda: ffprobe,
                        get_configured_proxy=lambda: None,
                        is_chat_recording_enabled=lambda *_: False,
                        play_notification_sound=lambda **_: None,
                        probe_recording_live_status=lambda *_, **__: "unknown",
                        log_retry_event=capture_retry,
                    ),
                ):
                    result = recording.run_yt_dlp_with_retry(
                        command, str(output), max_attempts=4 if session_id else 1, min_duration_seconds=0,
                        post_stream_check_seconds=0, max_reconnects=0, base_delay=0, channel_name=None,
                        session_id=session_id)
                    finalized = recording.finalize_part_file(str(output))
            finally:
                timer.cancel()
                if stop_thread:
                    stop_monitor.set()
                    stop_thread.join(timeout=1)
                    stop_flag.unlink(missing_ok=True)
                    proxy_socket.close()
            assert not deadline_exceeded.is_set(), "Harness deadline stopped the owned process tree"
            elapsed = time.monotonic() - started
            probe = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration:stream=codec_type",
                                    "-of", "json", finalized], capture_output=True, text=True,
                                   timeout=10, creationflags=NO_WINDOW, check=True)
            metadata = json.loads(probe.stdout)
            log_text = log_path.read_text(encoding="utf-8")
            results[name] = {"core_return": result, "elapsed_seconds": round(elapsed, 3),
                             "output": finalized, "bytes": Path(finalized).stat().st_size,
                             "probe": metadata, "watchdog_observed": "[WATCHDOG_STALL]" in log_text,
                             "network_error_event": "[NETWORK_ERROR]" in log_text,
                             "core_source_sha256": source_hash}
            assert {stream["codec_type"] for stream in metadata["streams"]} >= {"video", "audio"}
            if name == "finite":
                assert result and 9 <= float(metadata["format"]["duration"]) <= 11, results[name]
                assert "state=ended reason=completed" in log_text and not results[name]["watchdog_observed"]
            elif name == "stalled":
                assert result is False and results[name]["watchdog_observed"], results[name]
                assert "state=incomplete reason=retry_exhausted" in log_text and not results[name]["network_error_event"]
            else:
                assert result and "[DIRECT_FALLBACK] proxy_failures=3" in log_text, results[name]
                assert "state=ended reason=stopped" in log_text and not results[name]["watchdog_observed"]
                results[name]["direct_fallback_observed"] = True
                results[name]["uuid_stop_observed"] = True
            print(name, json.dumps(results[name], ensure_ascii=False), flush=True)
        assert hashlib.sha256((ROOT / "stream_chat_recorder.py").read_bytes()).hexdigest() == source_hash, "Core source changed during smoke run"
        results["passed"] = True
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=2)
        monitor_stop.set()
        monitor_thread.join(timeout=1)
        alive_before_cleanup = [process.pid for process in owned_alive(observed)]
        if alive_before_cleanup:
            stop_owned(observed)
        results["owned_descendants_observed"] = list(observed)
        results["owned_descendants_alive_before_cleanup"] = alive_before_cleanup
        results["owned_descendants_still_alive"] = [process.pid for process in owned_alive(observed)]
        results["events"] = events
        result_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        assert not results["owned_descendants_still_alive"], results["owned_descendants_still_alive"]


if __name__ == "__main__":
    main()
