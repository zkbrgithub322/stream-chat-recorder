"""Windows Twitch live recorder and recording-session reprocessor."""

import argparse
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlsplit, urlparse
import uuid

import requests

from lib import connection_policy, recording_quality, recording_runtime, recording_sessions
from lib.app_paths import (
    CHAT_RENDERING_TOOLS, RECORDING_TOOLS, TOOL_DOWNLOADS_ENV, automatic_tools_enabled, data_dir,
    default_recording_directory, find_external_tool,
)
from lib.app_version import APP_VERSION
from lib.cli_output import ParentProcessMonitor, is_broken_pipe_error, restore_cli_output_streams
from lib.i18n import tr
from lib.chat_position_gui import is_streamer_chat_enabled, load_chat_position, prompt_chat_position_gui
from lib.chat_recorder import (
    TwitchLiveChatRecorder,
    composite_chat_onto_video,
    convert_raw_chat_to_td_json,
    get_twitch_user_info,
    render_chat_video,
)

logger = logging.getLogger(__name__)
FFMPEG_DTS_DELTA_THRESHOLD_SECONDS = 60
DEFAULT_CHAT_DELAY_SECONDS = 8.0
_ffmpeg_dts_threshold_supported = None
_CHANNEL_NAME = re.compile(r"[a-z0-9_]{1,25}", re.IGNORECASE | re.ASCII)
_TWITCH_HOSTS = {"twitch.tv", "www.twitch.tv", "m.twitch.tv", "go.twitch.tv"}
_NO_CONSOLE = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def get_default_directory():
    return os.fspath(default_recording_directory())


def _require_tool(name):
    path = find_external_tool(name)
    if path is None:
        raise FileNotFoundError(tr("Программа {name} не найдена. Установите её или поместите в папку tools.").format(name=name))
    return path


def _prepare_tools(names, *, stop_file=None):
    if not automatic_tools_enabled():
        return
    missing = [name for name in names if find_external_tool(name) is None]
    if not missing:
        return
    from lib.tool_setup import ensure_tools

    try:
        if os.environ.get(TOOL_DOWNLOADS_ENV) == "0":
            raise FileNotFoundError(tr("Не хватает инструментов записи. Откройте «Инструменты для записи» в настройках."))
        if stop_file is not None:
            emit_recording_lifecycle("checking", "tool_setup")
        ensure_tools(missing, notify=lambda line: print(line, flush=True),
                     should_stop=stop_file.is_file if stop_file is not None else None)
    except InterruptedError:
        raise
    except OSError as error:
        if stop_file is not None:
            print(f"[TOOL_SETUP_ERROR] {error}", flush=True)
        raise


def get_ffmpeg_path():
    return _require_tool("ffmpeg")


def get_ffprobe_path():
    return _require_tool("ffprobe")


def _channel_login(value):
    value = value.strip()
    if "://" in value or value.lower().startswith(("twitch.tv/", "www.twitch.tv/", "m.twitch.tv/", "go.twitch.tv/")):
        parsed = urlsplit(value if "://" in value else f"https://{value}")
        if (parsed.scheme not in {"http", "https"} or parsed.hostname not in _TWITCH_HOSTS
                or parsed.username is not None or parsed.port not in {None, 80, 443}):
            raise ValueError(tr("Укажите имя канала Twitch или ссылку на канал."))
        value = parsed.path.strip("/")
    else:
        value = value.lstrip("@#")
    if not _CHANNEL_NAME.fullmatch(value):
        raise ValueError(tr("Укажите имя канала Twitch или ссылку на канал."))
    return value.lower()


def is_chat_recording_enabled(channel=None):
    override = os.environ.get("STREAMCHATRECORDER_RECORD_CHAT")
    if override is not None:
        return override == "1"
    from stream_chat_recorder_gui import load_gui_settings

    return bool(load_gui_settings().get("record_chat", True)) and (not channel or is_streamer_chat_enabled(channel))


def new_live_recording_target(channel, session_id=None, *, directory=None):
    session_id = uuid.UUID(session_id).hex if session_id else uuid.uuid4().hex
    stamp = datetime.now().strftime("%Y-%m-%d %H-%M-%S")
    folder = Path(directory or get_default_directory()).expanduser().resolve()
    return session_id, str(folder / f"{_channel_login(channel)} - Live - {stamp} [{session_id}].mp4")


def format_duration_hms(seconds):
    hours, remainder = divmod(max(0, int(seconds)), 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"


def log_retry_event(label, attempt, error=None, success=False):
    try:
        folder = data_dir() / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        detail = "succeeded" if success else f"failed: {error}"
        line = f"{datetime.now().isoformat(timespec='seconds')} {label} (attempt {attempt}): {detail}\n"
        with (folder / "recording-retries.log").open("a", encoding="utf-8") as stream:
            stream.write(connection_policy.redact_proxy_credentials(line))
    except OSError as error:
        logger.debug("Retry log unavailable: %s", error)


def _download_options(ffmpeg_path, quality):
    options = [
        "--ignore-config", "--no-warnings", "--ffmpeg-location", ffmpeg_path,
        "--hls-use-mpegts", "--socket-timeout", "15", "--retries", "3",
        "--fragment-retries", "3", "--no-live-from-start",
    ]
    if ffmpeg_accepts_dts_delta_threshold():
        options += ["--downloader-args", f"ffmpeg_i:-dts_delta_threshold {FFMPEG_DTS_DELTA_THRESHOLD_SECONDS}"]
    return options + recording_quality.live_format_args(quality)


def quick_record_stream(streamer_or_url, *, skip_chat_gui=False, output_dir=None, wait=False,
                        session_id=None, direct=False, quality=recording_quality.DEFAULT_RECORDING_QUALITY,
                        delete_source_after_chat=False, cleanup_recording_artifacts=False):
    """Record a Twitch channel now or wait for its next broadcast."""
    channel_name = _channel_login(streamer_or_url)
    session_id, output_path = new_live_recording_target(channel_name, session_id, directory=output_dir)
    directory = Path(output_path).parent
    directory.mkdir(parents=True, exist_ok=True)
    free_bytes, low_disk = check_disk_space(directory)
    if low_disk:
        print(tr("На диске для записей ({directory}) осталось {free_gb:.1f} ГБ.").format(directory=directory, free_gb=free_bytes / (1024 ** 3)))
    if not skip_chat_gui and is_chat_recording_enabled(channel_name):
        prompt_chat_position_gui(channel_name)

    stop_file = Path(tempfile.gettempdir()) / f"stop_{session_id}.flag"
    try:
        _prepare_tools(RECORDING_TOOLS, stop_file=stop_file)
    except InterruptedError:
        stop_file.unlink(missing_ok=True)
        emit_recording_lifecycle("cancelled", "stopped")
        return None

    command = [_require_tool("yt-dlp")]
    command += _download_options(get_ffmpeg_path(), quality)
    get_ffprobe_path()
    if wait:
        command.extend(["--wait-for-video", "30"])
    command.extend([f"https://www.twitch.tv/{channel_name}", "-o", output_path])
    command = configure_live_download(command, direct=direct)
    final_path = run_yt_dlp_with_retry(
        command, output_path=output_path, max_attempts=None if wait else 4,
        log_label=f"{'wait_and_record' if wait else 'quick_record'}: {channel_name}",
        channel_name=channel_name, session_id=session_id,
        delete_source_after_chat=delete_source_after_chat,
        cleanup_recording_artifacts=cleanup_recording_artifacts,
    )
    if final_path:
        print(f"Live recording saved to {final_path}")
        return True
    return final_path


def ffmpeg_accepts_dts_delta_threshold():
    """True only if the ffmpeg in use accepts -dts_delta_threshold both before an input and
    among the output options (yt-dlp places its extra arguments in both spots). Probed once
    with a 0.05 s synthetic run; any doubt means False, so a recording can never fail
    because of an option this script added."""
    global _ffmpeg_dts_threshold_supported
    if _ffmpeg_dts_threshold_supported is not None:
        return _ffmpeg_dts_threshold_supported
    supported = False
    try:
        ffmpeg = get_ffmpeg_path()
        value = str(FFMPEG_DTS_DELTA_THRESHOLD_SECONDS)
        base = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin"]
        src = ["-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono", "-t", "0.05"]
        probes = (
            base + ["-dts_delta_threshold", value] + src + ["-f", "null", "-"],
            base + src + ["-dts_delta_threshold", value, "-f", "null", "-"],
        )
        supported = all(
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, creationflags=_NO_CONSOLE).returncode == 0
            for cmd in probes
        )
    except (Exception, SystemExit):
        supported = False
    _ffmpeg_dts_threshold_supported = supported
    return supported


def get_configured_proxy():
    """
    Best-effort detection of the system/env-configured HTTP(S) proxy, so
    retry logic can check reachability directly instead of guessing.
    Returns (host, port) or None if no proxy is detected.
    """
    for var in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        val = os.environ.get(var)
        if val:
            try:
                parsed = urlparse(val if "://" in val else f"http://{val}")
                if parsed.hostname and parsed.port:
                    return parsed.hostname, parsed.port
            except Exception:
                pass

    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                 r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
                proxy_enable, _ = winreg.QueryValueEx(key, "ProxyEnable")
                if proxy_enable:
                    proxy_server, _ = winreg.QueryValueEx(key, "ProxyServer")
                    parts = proxy_server.split(";") if "=" in proxy_server else [proxy_server]
                    for part in parts:
                        part = part.strip()
                        if "=" in part:
                            scheme, _, addr = part.partition("=")
                            if scheme not in ("http", "https"):
                                continue
                        else:
                            addr = part
                        host, _, port = addr.partition(":")
                        if host and port.isdigit():
                            return host, int(port)
        except Exception:
            pass

    return None


def play_notification_sound(warning=False):
    """Best-effort audio cue (Windows only) so long unattended waits don't need console babysitting."""
    if os.name != "nt":
        return
    try:
        import winsound
        winsound.MessageBeep(winsound.MB_ICONEXCLAMATION if warning else winsound.MB_OK)
    except Exception:
        pass


def check_disk_space(directory, warn_gb=2):
    """
    Best-effort free-space check for the drive containing `directory`.
    Returns (free_bytes, is_low); (None, False) if it can't be determined
    (e.g. the directory doesn't exist yet).
    """
    try:
        usage = shutil.disk_usage(directory)
        return usage.free, usage.free < warn_gb * (1024 ** 3)
    except Exception:
        return None, False


def configure_live_download(command, *, direct=False):
    route = connection_policy.select_recording_route(connection_policy.command_proxy_url(command), direct=direct)
    label = connection_policy.route_description(route)
    command = connection_policy.proxy_download_command(command, route.proxy_url or "")
    print(tr("Маршрут записи: {label}").format(label=label), flush=True)
    print("\nCommand: " + connection_policy.redact_proxy_credentials(" ".join(command)) + "\n", flush=True)
    return command


def strip_wait_for_video_flag(command):
    """Removes --wait-for-video and its value, if present, so a reconnect probe fails fast on 'not live' instead of looping internally for 30s+ per check."""
    result = []
    skip_next = False
    for arg in command:
        if skip_next:
            skip_next = False
            continue
        if arg == "--wait-for-video":
            skip_next = True
            continue
        result.append(arg)
    return result


def strip_proxy_args(command):
    """Removes --proxy and its argument from a command list, if present."""
    result = []
    skip_next = False
    for arg in command:
        if skip_next:
            skip_next = False
            continue
        if arg == "--proxy":
            skip_next = True
            continue
        if arg.startswith("--proxy="):
            continue
        result.append(arg)
    return result


def is_proxy_reachable(proxy, timeout=1.0):
    """Fast check whether a configured (host, port) proxy endpoint is accepting TCP connections."""
    if not proxy or not isinstance(proxy, (tuple, list)) or len(proxy) < 2:
        return False
    try:
        host = str(proxy[0])
        port = int(proxy[1])
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def set_output_path_arg(command, new_output_path):
    new_command = list(command)
    for i, arg in enumerate(new_command):
        if arg == "-o" and i + 1 < len(new_command):
            new_command[i + 1] = new_output_path
            break
    return new_command


def next_part_path(current_output_path, part_num):
    base, ext = os.path.splitext(current_output_path)
    base = re.sub(r'_part\d+$', '', base)
    return f"{base}_part{part_num}{ext}"


def stop_recording_process(process, timeout=5):
    """Stop and reap this owned child; never target an already exited PID."""
    if process is None or process.poll() is not None:
        return
    if sys.platform == "win32":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=0x08000000, timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            process.terminate()
        except ProcessLookupError:
            pass
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        # Popen.kill uses the owned process handle on Windows, not a stale PID.
        process.kill()
        process.wait(timeout=timeout)


def emit_recording_lifecycle(state, reason, *, part=1, attempt=1, has_media=False):
    """Stable GUI events describe observations, rather than guessing from errors."""
    try:
        print(f"[LIFECYCLE] state={state} reason={reason} part={part} attempt={attempt} has_media={int(bool(has_media))}", flush=True)
    except OSError as exc:
        if not is_broken_pipe_error(exc):
            raise


def probe_recording_live_status(channel_name, direct=False, *, proxy_url=None):
    """Bounded status check: only a valid stream:null response proves offline."""
    if not channel_name:
        return "unknown"
    bridge = None
    try:
        if not direct and proxy_url and connection_policy.socks_proxy_url(proxy_url):
            bridge = connection_policy.open_recording_proxy_bridge(proxy_url)
            if bridge is not None:
                proxy_url = bridge.proxy_url
        with requests.Session() as session:
            session.trust_env = not direct and proxy_url is None
            proxy = get_configured_proxy() if session.trust_env else None
            if proxy is not None:
                proxy_url = f"http://{proxy[0]}:{proxy[1]}"
            if proxy_url and not direct:
                session.proxies = {"http": proxy_url, "https": proxy_url}
            response = session.post("https://gql.twitch.tv/gql",
                headers={"Client-ID": "kimne78kx3ncx6brgo4mv6wki5h1ko"},
                json={"query": "query($login:String!){user(login:$login){stream{id}}}",
                      "variables": {"login": channel_name}}, timeout=(3, 5))
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict) or data.get("errors"):
                return "unknown"
            user = (data.get("data") or {}).get("user")
            if not isinstance(user, dict) or "stream" not in user:
                return "unknown"
            if user["stream"] is None:
                return "offline"
            return "live" if isinstance(user["stream"], dict) and user["stream"].get("id") else "unknown"
    except (requests.RequestException, ValueError, TypeError, AttributeError, OSError):
        return "unknown"
    finally:
        if bridge is not None:
            try:
                bridge.close()
            except Exception:
                pass


def _forward_recording_output(process, part_capture=None, failure_state=None):
    """Drain progress and consume timing credentials before forwarding to logs."""
    try:
        for line in iter(process.stdout.readline, ""):
            if not line:
                break
            if failure_state is not None:
                lower = line.lower()
                offline = "the channel is not currently live" in lower
                waiting = ("remaining time until next attempt" in lower
                           or "waiting for live stream" in lower or "waiting for video" in lower)
                if offline or waiting:
                    failure_state["offline"] = True
                    failure_state["confirmed_download_at"] = None
                    failure_state["recording_emitted"] = False
                    emit_recording_lifecycle("reconnecting" if failure_state.get("has_media") else "waiting",
                        "offline", part=failure_state.get("part", 1), attempt=failure_state.get("attempt", 1),
                        has_media=failure_state.get("has_media", False))
                if "__VODRECOVERY_SOURCE__" in line or "[download] destination:" in lower:
                    failure_state["offline"] = False
                    if failure_state.get("confirmed_download_at") is None:
                        failure_state["confirmed_download_at"] = time.monotonic()
                    emit_recording_lifecycle("checking", "source_confirmed",
                        part=failure_state.get("part", 1), attempt=failure_state.get("attempt", 1),
                        has_media=failure_state.get("has_media", False))
                if ("error" in lower or "failed" in lower) and any(token in lower for token in (
                    "timed out", "timeout", "connection", "proxy", "http error 5", "network is unreachable",
                    "name resolution", "unable to download webpage", "server error", "socket")):
                    failure_state["network_error"] = True
                media_time = re.search(r"\btime=\s*(\d+):(\d+):(\d+(?:\.\d+)?)", lower)
                if media_time and sum(float(value) * multiplier for value, multiplier
                                      in zip(media_time.groups(), (3600, 60, 1))) > 0:
                    failure_state["has_media"] = True
                    failure_state["part_has_media"] = True
                    failure_state["offline"] = False
                    if not failure_state.get("recording_emitted"):
                        emit_recording_lifecycle("recording", "downloading",
                            part=failure_state.get("part", 1), attempt=failure_state.get("attempt", 1), has_media=True)
                        failure_state["recording_emitted"] = True
            try:
                consumed = part_capture.observe_line(line) if part_capture else False
            except Exception as exc:
                logger.warning("Could not observe recording progress: %s", type(exc).__name__)
                consumed = False
            if consumed or "__VODRECOVERY_SOURCE__" in line or "__VODRECOVERY_BROADCAST__" in line:
                continue
            sys.stdout.write(connection_policy.redact_proxy_credentials(line))
            sys.stdout.flush()
    except (OSError, ValueError):
        pass
    finally:
        process.stdout.close()


def wait_for_reconnect_and_record(base_command, next_output_path, budget_seconds, interval_seconds, channel_name=None, reason="post_stream", runtime=None, direct_fallback=False, lifecycle=None, session_id=None, parent_exited=None):
    """
    Quietly polls -- a quick yt-dlp attempt with no --wait-for-video, not
    the recording's own long internal wait -- every interval_seconds for
    up to budget_seconds, to see whether a streamer who dropped
    mid-broadcast comes back. A "not live" failure here is expected and
    stays quiet; proxy-drop handling belongs to the normal retry loop,
    not this one. Returns (output_path, elapsed_seconds) for the new
    segment if a recording happened, or (None, None) if the budget ran
    out first.
    """
    probe_command = set_output_path_arg(strip_wait_for_video_flag(base_command), next_output_path)
    declared_proxy = connection_policy.command_proxy_url(probe_command)
    direct_fallback = direct_fallback or getattr(runtime, "direct_mode", False) or declared_proxy == ""
    socks_bridge = None
    http_proxy = connection_policy.http_proxy_url(declared_proxy)
    effective_declared_proxy = declared_proxy
    try:
        if not direct_fallback and connection_policy.socks_proxy_url(declared_proxy):
            socks_bridge = connection_policy.open_recording_proxy_bridge(declared_proxy)
            if socks_bridge is not None:
                http_proxy = socks_bridge.proxy_url
                probe_command = connection_policy.proxy_download_command(probe_command, http_proxy)
                effective_declared_proxy = http_proxy
        if direct_fallback:
            probe_command = connection_policy.direct_download_command(probe_command)
            if runtime:
                runtime.set_network_mode(direct=True)
        # Reconnect candidates must be fresh. An old completed file can make
        # yt-dlp exit successfully without recording a single new frame.
        if next_output_path:
            base = os.path.splitext(next_output_path)[0]
            for candidate in (next_output_path, next_output_path + ".part",
                              base + ".part", base + ".ts.part", base + ".mp4.part"):
                if os.path.isfile(candidate) and os.path.getsize(candidate) > 0:
                    raise FileExistsError(f"Refusing to reuse existing reconnect media: {candidate}")
        deadline = time.monotonic() + budget_seconds
        probe_cflags = 0x08000000 if (sys.platform == "win32" and (os.environ.get("STREAMCHATRECORDER_NO_WINDOW") == "1" or not sys.stdin or not getattr(sys.stdin, "isatty", lambda: False)())) else 0
        stop_key = session_id or (channel_name.lower() if channel_name else 'rec')
        stop_flag_file = os.path.join(tempfile.gettempdir(), f"stop_{stop_key}.flag")
        part_match = re.search(r"_part(\d+)(?:\.[^.]+)?$", next_output_path or "")
        part_number = int(part_match.group(1)) if part_match else 1
        lifecycle = lifecycle if lifecycle is not None else {}
        lifecycle["part"] = part_number

        desc = tr("Проверка перезапуска стрима")
        print(f"\n\033[93m[RECONNECT_CHECK] remaining={int(budget_seconds)} budget={int(budget_seconds)} reason={reason}\033[0m")
        sys.stdout.flush()

        while True:
            # Check if user requested to skip wait / stop immediately from GUI
            if os.path.isfile(stop_flag_file) or (parent_exited and parent_exited()):
                if os.path.isfile(stop_flag_file):
                    try:
                        os.remove(stop_flag_file)
                    except Exception:
                        pass
                print("\n\033[92m" + tr("Проверка реконнекта пропущена пользователем. Запуск обработки видео...") + "\033[0m")
                sys.stdout.flush()
                return None, None

            if time.monotonic() >= deadline:
                return None, None

            # A previous failed probe must not spend the next attempt's startup
            # allowance. Keep only session media and aggregate watchdog evidence.
            lifecycle.update(offline=False, network_error=False, confirmed_download_at=None,
                             part_has_media=False, recording_emitted=False)
            attempt_start = time.monotonic()
            part_capture = None
            drain_thread = None
            process = None
            try:
                # This command becomes a full recording as soon as the channel is
                # live. Keep watching the GUI stop flag throughout that recording.
                if runtime:
                    part_capture = runtime.start_segment(next_output_path, reason=reason)
                    download_command = part_capture.command(probe_command)
                else:
                    download_command = probe_command
                process = subprocess.Popen(download_command, creationflags=probe_cflags,
                                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                           text=True, encoding="utf-8", errors="replace", bufsize=1,
                                           env=connection_policy.download_environment(direct=direct_fallback,
                                                                                      proxy_url=http_proxy))
                drain_thread = threading.Thread(target=_forward_recording_output,
                                                args=(process, part_capture, lifecycle), daemon=True)
                drain_thread.start()

                last_growth_time = time.monotonic()
                last_known_size = 0
                has_recorded_bytes = False
                watchdog_stall = False
                stall_reason = "media_stall"
                STALL_LIMIT = 35.0

                cand_dir = os.path.dirname(os.path.abspath(next_output_path)) if next_output_path else None
                cand_base = os.path.basename(next_output_path) if next_output_path else None
                cand_prefix = os.path.splitext(cand_base)[0] if cand_base else None

                while process.poll() is None:
                    if part_capture:
                        part_capture.sample()
                    if os.path.isfile(stop_flag_file):
                        stop_recording_process(process)
                        drain_thread.join(timeout=2.0)
                        if part_capture:
                            part_capture.finish(process.returncode, reason="stopped")
                        # Leave the flag for the caller, so a stopped resumed
                        # recording is finalized without another reconnect attempt.
                        recorded = finalize_part_file(next_output_path)
                        if recorded and os.path.isfile(recorded) and os.path.getsize(recorded) > 0:
                            return recorded, time.monotonic() - attempt_start
                        return None, None

                    now = time.monotonic()
                    curr_size = 0
                    if next_output_path:
                        candidates = [
                            next_output_path,
                            next_output_path + ".part",
                        ]
                        if cand_prefix and cand_dir:
                            candidates.extend([
                                os.path.join(cand_dir, f"{cand_prefix}.part"),
                                os.path.join(cand_dir, f"{cand_prefix}.ts.part"),
                                os.path.join(cand_dir, f"{cand_prefix}.mp4.part"),
                            ])
                        for cand in candidates:
                            try:
                                if cand and os.path.isfile(cand):
                                    s = os.path.getsize(cand)
                                    if s > curr_size:
                                        curr_size = s
                            except OSError:
                                pass

                    if curr_size > 1024 or lifecycle.get("part_has_media"):
                        has_recorded_bytes = True
                    if curr_size > 1024:
                        lifecycle["has_media"] = True
                        if not lifecycle.get("recording_emitted"):
                            emit_recording_lifecycle("recording", "downloading", part=part_number, has_media=True)
                            lifecycle["recording_emitted"] = True

                    if curr_size > last_known_size:
                        last_known_size = curr_size
                        last_growth_time = now
                    elif has_recorded_bytes and not lifecycle.get("offline"):
                        stall_duration = now - last_growth_time
                        if stall_duration >= STALL_LIMIT:
                            print(f"\n\033[91m[WATCHDOG_STALL] stall_seconds={int(stall_duration)} size={curr_size} pid={process.pid}\033[0m")
                            print("\033[91m⚠ [WATCHDOG] " + tr("Зависание видеопотока при реконнекте ({seconds} с). Перезапуск...").format(seconds=int(stall_duration)) + "\033[0m")
                            sys.stdout.flush()
                            watchdog_stall = True
                            emit_recording_lifecycle("checking", "media_stall", part=part_number,
                                                     has_media=lifecycle.get("has_media", False))
                            stop_recording_process(process)
                            break

                    if runtime and os.environ.get("STREAMCHATRECORDER_NO_WINDOW") == "1":
                        runtime.report_video_status(next_output_path, part_number, curr_size,
                                                    last_growth_time if last_known_size else None)

                    confirmed_at = lifecycle.get("confirmed_download_at")
                    if not has_recorded_bytes and not lifecycle.get("offline") and confirmed_at is not None and now - confirmed_at >= 60:
                        watchdog_stall, stall_reason = True, "startup_timeout"
                        emit_recording_lifecycle("checking", stall_reason, part=part_number,
                                                 has_media=lifecycle.get("has_media", False))
                        stop_recording_process(process)
                        break

                    time.sleep(0.4)
                process.wait(timeout=5)
                drain_thread.join(timeout=2.0)
                if watchdog_stall:
                    lifecycle["watchdog"] = stall_reason
                    lifecycle["offline"] = probe_recording_live_status(
                        channel_name, **connection_policy.recording_probe_options(direct_fallback, effective_declared_proxy)) == "offline"
                    if lifecycle["offline"]:
                        emit_recording_lifecycle("reconnecting", "offline", part=part_number,
                                                 has_media=lifecycle.get("has_media", False))
                if part_capture:
                    part_capture.finish(process.returncode,
                                        reason="offline" if lifecycle.get("offline") else
                                        stall_reason if watchdog_stall else "completed" if process.returncode == 0 else
                                        "network_error" if lifecycle.get("network_error") else "failed")
                if watchdog_stall or process.returncode:
                    # A network failure can happen after the resumed file started.
                    # Return it as a completed part rather than reuse its filename.
                    recorded = finalize_part_file(next_output_path)
                    if recorded and os.path.isfile(recorded) and os.path.getsize(recorded) > 0:
                        return recorded, time.monotonic() - attempt_start
                    raise subprocess.CalledProcessError(process.returncode or 1, probe_command)
                recorded = finalize_part_file(next_output_path)
                if recorded and os.path.isfile(recorded) and os.path.getsize(recorded) > 0:
                    lifecycle.pop("watchdog", None)
                    return recorded, time.monotonic() - attempt_start
                raise RuntimeError("Downloader finished without producing recorded media")
            except KeyboardInterrupt:
                stop_recording_process(process)
                if part_capture:
                    part_capture.finish(reason="interrupted")
                raise
            except Exception:
                stop_recording_process(process)
                if part_capture:
                    part_capture.finish(getattr(process, "returncode", None), reason="failed")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None, None
                rem_sec = int(remaining)
                m, s = divmod(rem_sec, 60)
                h, m = divmod(m, 60)
                rem_str = f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"
                print(f"\033[93m[RECONNECT_CHECK] remaining={rem_sec} budget={int(budget_seconds)} reason={reason} | {desc}. "
                      + tr("До конца ожидания осталось {time}...").format(time=rem_str) + "\033[0m")
                sys.stdout.flush()

                # Responsive sleep checking for stop flag every 0.5s
                sleep_deadline = time.monotonic() + min(interval_seconds, remaining)
                while time.monotonic() < sleep_deadline:
                    if os.path.isfile(stop_flag_file) or (parent_exited and parent_exited()):
                        if os.path.isfile(stop_flag_file):
                            try:
                                os.remove(stop_flag_file)
                            except Exception:
                                pass
                        print("\n\033[92m" + tr("Проверка реконнекта пропущена пользователем. Запуск обработки видео...") + "\033[0m")
                        sys.stdout.flush()
                        return None, None
                    time.sleep(0.5)
    finally:
        if socks_bridge is not None:
            try:
                socks_bridge.close()
            except Exception:
                pass


def check_recording_av_sync(path, tolerance_seconds=5.0):
    """Compares the audio and video track lengths of a finished recording. Returns
    (video_seconds, audio_seconds) when they differ by more than tolerance_seconds -- the
    signature of audio that has drifted out of sync -- otherwise None. Never raises, and
    returns None whenever the lengths can't be read (e.g. containers that don't store
    per-track durations)."""
    try:
        if not path or not os.path.exists(path):
            return None
        probe_cflags = 0x08000000 if sys.platform == "win32" else 0
        result = subprocess.run(
            [get_ffprobe_path(), "-v", "error", "-show_entries", "stream=codec_type,duration",
             "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=120, creationflags=probe_cflags
        )
        video = audio = None
        for line in result.stdout.splitlines():
            parts = line.strip().split(",")
            if len(parts) < 2:
                continue
            try:
                seconds = float(parts[1])
            except ValueError:
                continue
            if parts[0] == "video" and video is None:
                video = seconds
            elif parts[0] == "audio" and audio is None:
                audio = seconds
        if video is not None and audio is not None and abs(video - audio) > tolerance_seconds:
            return video, audio
    except (Exception, SystemExit):
        pass
    return None


def report_av_length_mismatch(paths, log_label="recording", attempt=1):
    """Loudly flags finished recordings whose audio and video lengths disagree, so a drifted
    recording is noticed the moment it ends instead of hours later. Informational only."""
    for path in paths:
        mismatch = check_recording_av_sync(path)
        if not mismatch:
            continue
        video_s, audio_s = mismatch
        name = os.path.basename(path)
        print(
            f"\n\033[91m⚠ {name}: audio is {abs(video_s - audio_s):.0f}s "
            f"{'shorter' if audio_s < video_s else 'longer'} than the video "
            f"({format_duration_hms(audio_s)} vs {format_duration_hms(video_s)}). "
            f"The sound will not line up with the picture. Keep the file — it can usually be repaired.\033[0m"
        )
        log_retry_event(log_label, attempt, f"A/V length mismatch in {name}: video {video_s:.1f}s, audio {audio_s:.1f}s")
        play_notification_sound(warning=True)


def finalize_part_file(output_path):
    """Finalize partial media, without treating yt-dlp's .ytdl metadata as video."""
    if not output_path:
        return None
    if os.path.isfile(output_path) and os.path.getsize(output_path) > 0:
        return output_path

    candidates = [
        output_path + ".part",
        os.path.splitext(output_path)[0] + ".part",
        os.path.splitext(output_path)[0] + ".ts.part",
        os.path.splitext(output_path)[0] + ".mp4.part",
    ]
    for cand in candidates:
        if os.path.isfile(cand) and os.path.getsize(cand) > 0:
            source_mtime = os.path.getmtime(cand)
            print("\033[96m  " + tr("Финализация файла записи: {source} → {destination}...").format(source=os.path.basename(cand), destination=os.path.basename(output_path)) + "\033[0m")
            try:
                ffmpeg_bin = get_ffmpeg_path()
                cflags = 0x08000000 if sys.platform == "win32" else 0
                cmd = [ffmpeg_bin, "-y", "-v", "error", "-i", cand,
                       "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                       "-af", "aresample=async=1", output_path]
                res = subprocess.run(cmd, creationflags=cflags)
                if res.returncode == 0 and os.path.isfile(output_path) and os.path.getsize(output_path) > 0:
                    # Chat alignment uses media completion time, not remux time.
                    os.utime(output_path, (source_mtime, source_mtime))
                    try:
                        os.remove(cand)
                    except Exception:
                        pass
                    return output_path
            except Exception:
                pass

            try:
                os.replace(cand, output_path)
                return output_path
            except Exception:
                return cand

    return output_path if os.path.isfile(output_path) else None


def collect_recorded_parts(output_path, part_num, current_output=None):
    """Include the original first file even when stopping before part1 rename."""
    candidates = [output_path]
    if output_path:
        candidates.extend(next_part_path(output_path, i) for i in range(1, part_num + 1))
    candidates.append(current_output)
    result = []
    for candidate in candidates:
        if candidate and candidate not in result and os.path.isfile(candidate) and os.path.getsize(candidate) > 0:
            result.append(candidate)
    return result


def _probe_media_streams(path, ffprobe_bin, timeout=20):
    """Return basic stream presence and finite duration for a local media file."""
    if not path or not os.path.isfile(path):
        return None
    cflags = _NO_CONSOLE
    try:
        result = subprocess.run(
            [ffprobe_bin, "-v", "error", "-protocol_whitelist", "file",
             "-show_entries", "format=duration:stream=codec_type,duration:stream_disposition=attached_pic",
             "-of", "json", os.path.abspath(path)],
            capture_output=True, timeout=timeout, creationflags=cflags,
        )
        if result.returncode != 0:
            return None
        metadata = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return None

    streams = [stream for stream in metadata.get("streams", [])
               if isinstance(stream, dict) and not (stream.get("disposition") or {}).get("attached_pic")]
    has_video = any(stream.get("codec_type") == "video" for stream in streams)
    has_audio = any(stream.get("codec_type") == "audio" for stream in streams)
    duration = None
    for candidate in (
        *(stream.get("duration") for stream in streams if stream.get("codec_type") == "video"),
        metadata.get("format", {}).get("duration") if isinstance(metadata.get("format"), dict) else None,
        *(stream.get("duration") for stream in streams if stream.get("codec_type") == "audio"),
    ):
        try:
            value = float(candidate)
        except (TypeError, ValueError):
            continue
        if 0 < value < float("inf"):
            duration = value
            break
    return {"has_video": has_video, "has_audio": has_audio, "duration": duration}


def _verify_composited_video(source_path, composited_path, ffprobe_bin, expected_duration=None):
    """Verify composited video integrity before removing the original video without chat."""
    if not source_path or not composited_path:
        return False
    if not os.path.isfile(source_path) or not os.path.isfile(composited_path):
        return False
    if os.path.normcase(os.path.realpath(source_path)) == os.path.normcase(os.path.realpath(composited_path)):
        return False
    try:
        if os.path.getsize(composited_path) <= 1024:
            return False
    except OSError:
        return False

    comp = _probe_media_streams(composited_path, ffprobe_bin)
    if not comp or not comp["has_video"] or not comp["duration"]:
        return False

    src = _probe_media_streams(source_path, ffprobe_bin)
    if src is None:
        return False
    if src["has_audio"] and not comp["has_audio"]:
        return False

    ref_duration = src["duration"] or (
        expected_duration if isinstance(expected_duration, (int, float)) and 0 < expected_duration < float("inf") else None
    )
    if ref_duration:
        if comp["duration"] < max(0.5, ref_duration * 0.90):
            return False
        if abs(comp["duration"] - ref_duration) > max(10.0, ref_duration * 0.15):
            return False
    return True


def _is_inside_raw_chats_archive(path):
    if not path:
        return False
    try:
        candidates = (Path(path), Path(path).resolve())
    except OSError:
        candidates = (Path(path),)
    return any(
        parent.name.casefold() == "raw_chats" and parent.parent.name.casefold() == "logs"
        for candidate in candidates
        for parent in candidate.parents
    )


def _cleanup_session_output_artifacts(output_path, part_num, finished_files, chat_recorder, *, session_has_media=True):
    """Clean temporary files in the recording folder for this session, never touching logs/raw_chats."""
    working_raw = getattr(chat_recorder, "raw_log_path", None) if chat_recorder else None
    backup_raw = getattr(chat_recorder, "backup_raw_log_path", None) if chat_recorder else None
    if working_raw and os.path.isfile(working_raw) and not _is_inside_raw_chats_archive(working_raw):
        try:
            working_size = os.path.getsize(working_raw)
        except OSError:
            working_size = None
        can_remove_raw = working_size == 0
        if not can_remove_raw and working_size is not None and backup_raw and os.path.isfile(backup_raw):
            try:
                distinct = (os.path.normcase(os.path.realpath(working_raw))
                            != os.path.normcase(os.path.realpath(backup_raw)))
                if distinct and os.path.getsize(backup_raw) >= working_size:
                    can_remove_raw = True
            except OSError:
                pass
        if can_remove_raw:
            try:
                os.remove(working_raw)
            except OSError:
                pass

    seed_paths = []
    if output_path:
        seed_paths.append(output_path)
        for index in range(1, max(1, int(part_num)) + 1):
            seed_paths.append(next_part_path(output_path, index))
    for path in finished_files or ():
        if path:
            seed_paths.append(path)

    stems = {}
    for candidate in seed_paths:
        if not candidate:
            continue
        abs_path = os.path.abspath(candidate)
        stem_path = os.path.splitext(abs_path)[0]
        if stem_path.lower().endswith(".mp4") or stem_path.lower().endswith(".ts"):
            stem_path = os.path.splitext(stem_path)[0]
        stems.setdefault(os.path.normcase(stem_path), (stem_path, abs_path))

    for stem_path, abs_path in stems.values():
        parent_dir = os.path.dirname(stem_path)
        stem_name = os.path.basename(stem_path)
        always_remove = [
            f"{abs_path}.ytdl",
            f"{stem_path}.mp4.ytdl",
            f"{stem_path}.ytdl",
            f"{stem_path}.temp.mp4",
            f"{stem_path}_chat.json",
            f"{stem_path}_chat.mp4",
            f"{stem_path}_chat_mask.mp4",
        ]
        for artifact in always_remove:
            if artifact and os.path.isfile(artifact) and not _is_inside_raw_chats_archive(artifact):
                try:
                    os.remove(artifact)
                except OSError:
                    pass

        if os.path.isdir(parent_dir):
            prefix = f"{stem_name}."
            try:
                with os.scandir(parent_dir) as entries:
                    for entry in entries:
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        name_lower = entry.name.lower()
                        if entry.name.startswith(prefix) and (".part-frag" in name_lower or name_lower.endswith(".ytdl")):
                            try:
                                os.remove(entry.path)
                            except OSError:
                                pass
            except OSError:
                pass

        has_final_video = any(
            os.path.isfile(vpath) and os.path.getsize(vpath) > 1024
            for vpath in (
                abs_path if not abs_path.lower().endswith(".part") else "",
                f"{stem_path}.mp4",
                f"{stem_path}_with_chat.mp4",
            )
            if vpath
        )
        if not session_has_media or has_final_video:
            part_candidates = [
                f"{abs_path}.part" if not abs_path.lower().endswith(".part") else abs_path,
                f"{stem_path}.mp4.part",
                f"{stem_path}.ts.part",
                f"{stem_path}.part",
            ]
            for part_path in part_candidates:
                if part_path and os.path.isfile(part_path):
                    try:
                        os.remove(part_path)
                    except OSError:
                        pass
        if not session_has_media and abs_path and os.path.isfile(abs_path):
            try:
                if os.path.getsize(abs_path) < 1024:
                    os.remove(abs_path)
            except OSError:
                pass


def process_chat_for_recording(finished_files, channel_name, chat_recorder, recording_session=None, *,
                               output_paths=None, proxy=None,
                               delete_source_after_chat=False, cleanup_recording_artifacts=False):
    """Render captured chat and return the outcome for each finished media part."""
    finished_files = list(finished_files)
    retry = output_paths is not None

    def part_result(path, status, *, output_path=None, error=None):
        return dict(media_path=os.fspath(path) if path else None, status=status, output_path=output_path, error=error)

    def finish_results(parts):
        if parts and not retry and hasattr(recording_session, "note_processing_result"):
            error = next((part["error"] for part in parts if part["status"] == "failed"), None)
            recording_session.note_processing_result("error" if error else "ready", parts=parts, error=error)
        return parts

    if not chat_recorder:
        return finish_results([part_result(path, "no_chat") for path in finished_files])
    if not TwitchLiveChatRecorder:
        return finish_results([part_result(path, "failed", error=tr("Обработчик чата недоступен."))
                               for path in finished_files])

    # Check messages count from recorder or directly from file
    msg_count = getattr(chat_recorder, 'messages_count', 0)
    raw_log = getattr(chat_recorder, 'raw_log_path', None)
    backup_log = getattr(chat_recorder, 'backup_raw_log_path', None)
    available_logs = [path for path in (raw_log, backup_log)
                      if path and os.path.isfile(path)]
    if available_logs:
        # The working video drive can fill up while the permanent backup on
        # the application drive continues capturing chat successfully.
        raw_log = max(available_logs, key=os.path.getsize)
    else:
        return finish_results([part_result(path, "no_chat") for path in finished_files])
    protected_inputs = {os.path.normcase(os.path.realpath(path)) for path in (*finished_files, *available_logs) if path} if retry else set()
    if msg_count == 0:
        try:
            with open(raw_log, 'r', encoding='utf-8') as f:
                msg_count = sum(1 for line in f if '"PRIVMSG"' in line or '"USERNOTICE"' in line)
        except (OSError, UnicodeError) as error:
            return finish_results([part_result(path, "failed", error=tr("Не удалось прочитать архив чата. {error}").format(error=error))
                                   for path in finished_files])

    if msg_count == 0:
        print("\033[93m  No chat messages were captured during this recording.\033[0m")
        return finish_results([part_result(path, "no_chat") for path in finished_files])

    try:
        _prepare_tools(CHAT_RENDERING_TOOLS)
    except OSError as error:
        print(str(error), flush=True)
        return finish_results([part_result(path, "failed", error=str(error)) for path in finished_files])

    print(f"\n\033[96m  Processing recorded chat ({msg_count} messages)...\033[0m")
    proxy = get_configured_proxy() if proxy is None else proxy
    streamer_id, display_name = get_twitch_user_info(channel_name, proxy=proxy)
    if not streamer_id or streamer_id == 0:
        if raw_log and os.path.isfile(raw_log):
            try:
                with open(raw_log, 'r', encoding='utf-8') as f:
                    for line in f:
                        if '"room-id":' in line:
                            m = re.search(r'"room-id":\s*"(\d+)"', line)
                            if m:
                                streamer_id = int(m.group(1))
                                break
            except Exception:
                pass
    if not streamer_id or streamer_id == 0:
        streamer_id = 12826

    pos = load_chat_position(channel_name) if load_chat_position else {}
    chat_width = int(pos.get("width") if pos.get("width") is not None else 360)
    chat_height = int(pos.get("height") or 720)
    overlay_x = int(pos.get("x") if pos.get("x") is not None else 1540)
    overlay_y = int(pos.get("y") if pos.get("y") is not None else 20)
    font_size = int(pos.get("font_size") or 12)
    opacity = int(pos.get("opacity") if pos.get("opacity") is not None else 75)
    layout = str(pos.get("layout") or "overlay").lower()
    priority = str(pos.get("priority") or "Normal")
    outline = bool(pos.get("outline", True))

    delay_seconds = DEFAULT_CHAT_DELAY_SECONDS

    try:
        ffmpeg_bin = get_ffmpeg_path()
    except (Exception, SystemExit):
        ffmpeg_bin = "ffmpeg"

    try:
        ffprobe_bin = get_ffprobe_path()
    except (Exception, SystemExit):
        ffprobe_bin = "ffprobe"

    def process_part(idx, file_path, work_dir=None):
        if not file_path or not os.path.isfile(file_path):
            return part_result(file_path, "failed", error=tr("Файл части записи недоступен."))

        base_no_ext = os.path.splitext(file_path)[0]
        work_base = os.path.join(work_dir, "part") if work_dir else base_no_ext
        json_path = f"{work_base}_chat.json"
        chat_mp4 = f"{work_base}_chat.mp4"
        mask_mp4 = f"{work_base}_chat_mask.mp4"
        comp_mp4 = output_paths[file_path] if retry else f"{base_no_ext}_with_chat.mp4"
        staged_output = f"{work_base}_with_chat.mp4"
        if retry and os.path.normcase(os.path.realpath(comp_mp4)) in protected_inputs:
            return part_result(file_path, "failed", error=tr("Путь результата совпадает с исходным файлом сессии."))

        # Determine duration and video resolution of file
        width, height, duration = 1920, 1080, 0
        cflags = 0x08000000 if sys.platform == "win32" else 0
        try:
            cmd = [ffprobe_bin, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,duration", "-of", "csv=p=0", file_path]
            out = subprocess.check_output(cmd, timeout=10, creationflags=cflags).decode().strip().split(",")
            if len(out) >= 2 and out[0] and out[1]:
                width, height = int(out[0]), int(out[1])
            if len(out) >= 3 and out[2]:
                duration = float(out[2])
        except Exception:
            pass

        if not 0 < duration < float("inf"):
            try:
                cmd = [ffprobe_bin, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", file_path]
                duration = float(subprocess.check_output(cmd, timeout=10, creationflags=cflags).decode().strip())
            except Exception:
                duration = 0
        if not 0 < duration < float("inf"):
            if retry:
                duration = recording_runtime.recorded_progress_duration_seconds(recording_session, file_path)
                if not duration:
                    return part_result(file_path, "failed", error=tr("Не удалось определить длительность части записи."))
            else:
                duration = 3600.0

        # The position editor stores coordinates in a 1920x1080 canvas.
        # Scale per file; recordings of the same channel may change resolution.
        scale_x, scale_y = width / 1920.0, height / 1080.0
        render_width = min(width, max(2, int(round(chat_width * scale_x / 2)) * 2))
        scaled_height = min(height, max(2, int(round(chat_height * scale_y / 2)) * 2))
        render_x = max(0, min(width - render_width, round(overlay_x * scale_x)))
        render_y = max(0, min(height - scaled_height, round(overlay_y * scale_y)))
        render_font_size = max(1, round(font_size * scale_y))
        if layout == "side":
            # For side panel, chat matches full video height
            render_height = height
        else:
            render_height = scaled_height

        # Determine exact video start timestamp and log file
        out_dir = os.path.dirname(os.path.abspath(file_path))
        if cleanup_recording_artifacts and not retry:
            app_log_dir = os.path.join(data_dir(), "logs")
            os.makedirs(app_log_dir, exist_ok=True)
            chat_log_file = os.path.join(app_log_dir, "chat_render.log")
        else:
            chat_log_file = os.path.join(out_dir, "chat_render.log")
        def _log(msg):
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            try:
                with open(chat_log_file, "a", encoding="utf-8") as lf:
                    lf.write(f"[{ts}] {msg}\n")
            except Exception:
                pass
            print(f"  {msg}")

        _log(f"=== Processing chat for: {os.path.basename(file_path)} ===")
        _log(f"Video specs: duration={duration:.1f}s, res={width}x{height}, layout={layout}")

        try:
            file_mtime = os.path.getmtime(file_path)
            file_start_time = file_mtime - duration
        except Exception:
            file_mtime = None
            file_start_time = time.time() - duration

        rec_start = getattr(chat_recorder, 'start_wall_time', None) if (idx == 0 and chat_recorder) else None

        # If recorder start time is within reasonable delta of file start time (< 60s),
        # prefer rec_start. But if recorder was started hours earlier (waiting for stream to go live),
        # ALWAYS use actual file start time (file_mtime - duration)!
        timing = None
        if recording_session is not None:
            timing = recording_runtime.resolve_video_timing(recording_session, file_path, duration,
                                                            legacy_mtime=file_mtime)
            start_wall_time = timing["start_wall_time"]
            _log(f"Session timing: {timing['method']} ({timing['confidence']})")
            if timing.get("warning"):
                _log(f"Timing note: {timing['warning']}")
            if start_wall_time is None:
                _log("No usable timeline evidence. Raw chat preserved; overlay skipped.")
                return part_result(file_path, "failed", error=tr("В журнале нет достаточных данных для синхронизации чата."))
        elif rec_start and abs(rec_start - file_start_time) < 60.0:
            start_wall_time = rec_start
            _log(f"Using recorder start time: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(start_wall_time))} (delta: {abs(rec_start - file_start_time):.1f}s)")
        else:
            start_wall_time = file_start_time
            delta_str = f", recorder started {abs(rec_start - file_start_time):.1f}s earlier while waiting for stream" if rec_start else ""
            _log(f"Using file mtime - duration: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(start_wall_time))}{delta_str}")

        print(f"\033[94m  Converting chat for {os.path.basename(file_path)} (delay offset: {delay_seconds}s)...\033[0m")
        conversion_options = {}
        if timing is not None:
            conversion_options = {"strict_duration": True, "session_id": timing.get("session_id"),
                                  "local_clock_origin": timing.get("local_clock_origin"), "report_timing": _log}
        converted_json = None
        result = None
        comments_count = 0
        try:
            converted_json = convert_raw_chat_to_td_json(
                raw_log, json_path,
                streamer_login=channel_name, streamer_id=streamer_id,
                start_wall_time=start_wall_time, duration_seconds=duration, delay_seconds=delay_seconds,
                proxy=proxy, **conversion_options
            )
            if not converted_json:
                if not os.path.isfile(raw_log):
                    return part_result(file_path, "failed", error=tr("Архив чата недоступен."))
                _log("No chat comments matched the video timeframe.")
                return part_result(file_path, "no_comments")

            # Verify JSON has comments before rendering
            try:
                with open(converted_json, "r", encoding="utf-8") as jf:
                    jdata = json.load(jf)
                comments = jdata.get("comments") if isinstance(jdata, dict) else None
                if not isinstance(comments, list):
                    raise ValueError("Invalid comments field")
                comments_count = len(comments)
                _log(f"Converted chat JSON: {comments_count} comments found for video timeframe")
            except (OSError, ValueError) as je:
                _log(f"Failed to inspect chat JSON: {je}")
                return part_result(file_path, "failed", error=tr("Не удалось прочитать подготовленный JSON чата. {error}").format(error=je))

            if not comments_count:
                _log("WARNING: 0 comments matched the video timeframe! Skipping chat render/overlay to keep video clean.")
                print("\033[93m  ⚠ No chat comments fell into the video timeframe. Video overlay skipped to avoid blank overlay.\033[0m")
                return part_result(file_path, "no_comments")

            # Render chat video
            _log(f"Starting TwitchDownloader render: {render_width}x{render_height} font={render_font_size} outline={outline} priority={priority}")
            rendered = render_chat_video(
                converted_json, chat_mp4,
                width=render_width, height=render_height, framerate=30,
                generate_mask=(layout == "overlay"),
                font_size=render_font_size,
                priority=priority,
                outline=outline,
                proxy=proxy,
                log_callback=_log,
            )
            if not rendered or not os.path.isfile(chat_mp4) or not os.path.getsize(chat_mp4):
                _log("ERROR: Chat render failed or chat_mp4 was not produced.")
                print("\033[93m  Chat render failed or skipped.\033[0m")
                return part_result(file_path, "failed", error=tr("TwitchDownloader не создал видео чата."))

            # Composite chat onto video
            _log(f"Starting FFmpeg composite: overlay_x={render_x}, overlay_y={render_y}, opacity={opacity}%")
            composited = composite_chat_onto_video(
                file_path, chat_mp4, staged_output,
                layout=layout, mask_path=mask_mp4 if (layout == "overlay" and os.path.isfile(mask_mp4)) else None,
                ffmpeg_bin=ffmpeg_bin, overlay_x=render_x, overlay_y=render_y,
                opacity=opacity, chat_width=render_width, chat_height=render_height,
                total_duration=duration,
                priority=priority,
                target_width=width,
                target_height=height
            )
            if composited and os.path.isfile(staged_output) and os.path.getsize(staged_output):
                if retry:
                    os.replace(staged_output, comp_mp4)
                result = part_result(file_path, "success", output_path=os.path.abspath(comp_mp4))
                _log(f"SUCCESS: Video with chat saved to {comp_mp4}")
                print(f"\033[92m✓ Successfully saved video with chat: {os.path.basename(comp_mp4)}\033[0m")
                print(f"\033[92m✓ Live recording saved to {comp_mp4}\033[0m")
                # Auto-cleanup intermediate rendered files so only original .mp4 and _with_chat.mp4 remain
                for temp_f in [json_path, chat_mp4, mask_mp4]:
                    if temp_f and os.path.isfile(temp_f):
                        try:
                            os.remove(temp_f)
                        except Exception:
                            pass
            else:
                _log("ERROR: FFmpeg did not create a complete composite.")
                result = part_result(file_path, "failed", error=tr("FFmpeg не создал видео с чатом."))
        finally:
            if cleanup_recording_artifacts and not retry:
                for temp_f in (json_path, chat_mp4, mask_mp4):
                    if temp_f and os.path.isfile(temp_f):
                        try:
                            os.remove(temp_f)
                        except OSError:
                            pass
                if (result is None or result.get("status") != "success") and staged_output and staged_output != file_path and os.path.isfile(staged_output):
                    try:
                        os.remove(staged_output)
                    except OSError:
                        pass

        if retry:
            return result

        # Save complete flight-recorder metadata and master log entry
        try:
            meta_dir = os.path.join(data_dir(), "logs", "metadata")
            os.makedirs(meta_dir, exist_ok=True)
            meta_fname = f"{os.path.splitext(os.path.basename(file_path))[0]}_meta.json"
            meta_path = os.path.join(meta_dir, meta_fname)
            meta_record = {
                "recorded_at": datetime.now().isoformat(),
                "channel_name": channel_name,
                "video_file": os.path.abspath(file_path),
                "video_file_size_bytes": os.path.getsize(file_path) if os.path.isfile(file_path) else 0,
                "duration_seconds": duration,
                "resolution": [width, height],
                "file_mtime": file_mtime,
                "recording_timing": timing,
                "calculated_video_start_time": start_wall_time,
                "calculated_video_start_readable": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(start_wall_time)),
                "recorder_start_time": rec_start,
                "recorder_start_readable": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(rec_start)) if rec_start else None,
                "raw_chat_path": os.path.abspath(raw_log) if raw_log else None,
                "backup_raw_chat_path": getattr(chat_recorder, 'backup_raw_log_path', None),
                "comments_in_video": comments_count,
                "output_video_with_chat": result["output_path"],
                "chat_position": pos,
                "status": "success" if result["status"] == "success" else "video_only"
            }
            with open(meta_path, "w", encoding="utf-8") as mf:
                json.dump(meta_record, mf, ensure_ascii=False, indent=2)

            master_log_path = os.path.join(data_dir(), "logs", "master_activity.log")
            with open(master_log_path, "a", encoding="utf-8") as mlf:
                mlf.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {channel_name} | video: {os.path.basename(file_path)} ({duration:.0f}s) | comments: {meta_record['comments_in_video']} | status: {meta_record['status']} | meta: {meta_fname}\n")
            _log(f"Permanent flight recorder metadata archived to: {meta_path}")
        except Exception as me:
            _log(f"Warning: could not save metadata archive: {me}")

        if delete_source_after_chat and result["status"] == "success":
            if _verify_composited_video(file_path, comp_mp4, ffprobe_bin, expected_duration=duration):
                try:
                    os.remove(file_path)
                except OSError as exc:
                    _log(f"Could not delete original video without chat: {exc}")
                else:
                    result["source_deleted"] = True
                    _log(f"Deleted original video without chat: {os.path.basename(file_path)}")
                    print("  " + tr("Исходное видео без чата удалено: {filename}").format(filename=os.path.basename(file_path)))
            else:
                _log("Kept original video without chat because composited output failed verification.")
        return result

    parts = []
    total_parts = len(finished_files)
    for idx, file_path in enumerate(finished_files):
        print(f"  [CHAT_PART] part={idx + 1} total={total_parts} file={os.path.basename(file_path)}", flush=True)
        try:
            if retry:
                with tempfile.TemporaryDirectory(prefix=".stream-chat-",
                                                 dir=os.path.dirname(os.path.abspath(file_path))) as work_dir:
                    part = process_part(idx, file_path, work_dir)
            else:
                part = process_part(idx, file_path)
        except Exception as error:
            print(f"Chat processing failed for {file_path}: {error}")
            part = part_result(file_path, "failed", error=str(error) or type(error).__name__)
        parts.append(part)
    return finish_results(parts)


def process_recording_session(reference):
    """Reprocess existing media and timing under the selected session's lease."""
    with recording_sessions.claim_session_processing(reference) as claim:
        raw_chat, *backup_chat = claim.chat_paths
        recorder = SimpleNamespace(raw_log_path=raw_chat,
                                   backup_raw_log_path=backup_chat[0] if backup_chat else None,
                                   messages_count=0, start_wall_time=claim.data.get("created_wall_time"))
        parts = process_chat_for_recording(claim.media_paths, claim.data["channel"], recorder,
                                           recording_session=claim.data, output_paths=claim.output_paths)
        failed = [part for part in parts if part["status"] == "failed"]
        if failed:
            message = tr("Ошибок обработки · {failed} из {total}. {error}").format(failed=len(failed), total=len(parts), error=failed[0]["error"])
            claim.finish("error", parts=parts, error=message)
            raise ValueError(message)
        status = "recovered" if any(part["status"] == "success" for part in parts) else "skipped"
        claim.finish(status, parts=parts)
        outputs = sum(part["status"] == "success" for part in parts)
        print(tr("Обработка сессии завершена. Видео с чатом · {outputs} из {total}.").format(outputs=outputs, total=len(parts)))
    return True


def run_yt_dlp_with_retry(command, output_path=None, max_attempts=None, base_delay=10, max_delay=60,
                           log_label="recording", warn_after=5,
                           min_duration_seconds=5400, reconnect_budget_seconds=3600,
                           post_stream_check_seconds=1500,
                           reconnect_interval=30, max_reconnects=3,
                           channel_name=None, runtime=None, session_id=None,
                           delete_source_after_chat=False, cleanup_recording_artifacts=False):
    """
    Runs a yt-dlp command, retrying automatically with backoff if the
    process exits with an error (e.g. a local proxy client briefly
    refusing connections, or any other transient network blip) instead
    of aborting the whole wait.

    max_attempts=None retries indefinitely (Ctrl+C to cancel); pass a
    number to give up after that many failed attempts (returns False so
    the caller can fall back to something else).

    If output_path is given and a retry happens after that file has
    already started growing (recording was genuinely underway, not just
    waiting for the stream to start), the next attempt is redirected to
    a new "_partN" file instead of colliding with or losing it.

    A successful recording is followed by a reconnect check. The window
    is reconnect_budget_seconds at or below min_duration_seconds, and
    post_stream_check_seconds above that threshold. Use the accumulated
    media duration of this recording's parts and, when available, the
    evidenced broadcast age. Waiting and retry delays do not count as
    recorded media. If duration is uncertain, use the longer window
    unless the known media already exceeds the threshold.
    Either way the check polls every reconnect_interval seconds (without
    yt-dlp's own long wait loop, so we control the budget precisely) and,
    if the streamer comes back, resumes recording as the next part --
    itself re-checked the same way, up to max_reconnects times total.
    Set min_duration_seconds and/or post_stream_check_seconds to None/0
    to disable either check (or both, for the old "return immediately on
    any success" behavior).

    Returns the final output path on success, False on failure or confirmed
    offline without waiting, and None when stopped before recording media. If any
    part-splitting happened at all (from a dropped connection or a
    reconnect), the first segment is renamed to end in _part1 so the
    numbering reads consistently from part1 onward.
    """
    attempt = 0
    delay = base_delay
    current_command = list(command)
    current_output = output_path
    part_num = 1
    warned = False
    session_status = "failed"
    part_capture = None
    sub_proc = None
    chat_recorder = None
    declared_proxy = connection_policy.command_proxy_url(command)
    direct_fallback_active = bool(getattr(runtime, "direct_mode", False)) or declared_proxy == ""
    socks_bridge = None
    http_proxy = connection_policy.http_proxy_url(declared_proxy)
    effective_declared_proxy = declared_proxy
    proxy_consecutive_failures = 0
    session_has_media = False
    part_durations = {}
    capture_proxy = None if direct_fallback_active else (
        http_proxy if declared_proxy is not None else get_configured_proxy())

    record_chat = False
    parent_monitor = ParentProcessMonitor.from_env("STREAMCHATRECORDER_PARENT_PID")

    def finish_captured_chat(files):
        session = runtime.session if runtime else None
        try:
            if chat_recorder:
                chat_recorder.stop()
            if not files or record_chat is False or not channel_name:
                return None
            if not chat_recorder:
                raise RuntimeError(tr("Обработчик чата недоступен."))
            proxy = "" if direct_fallback_active else (capture_proxy if declared_proxy is not None else None)
            parts = process_chat_for_recording(
                files, channel_name, chat_recorder,
                recording_session=session, proxy=proxy,
                delete_source_after_chat=delete_source_after_chat,
                cleanup_recording_artifacts=cleanup_recording_artifacts,
            )
        except Exception as error:
            message = connection_policy.redact_proxy_credentials(str(error))
            print("\033[93m⚠ " + tr("Ошибка обработки чата: {error}").format(error=message) + "\033[0m")
            if session and files:
                session.note_processing_result("error", parts=[
                    dict(media_path=path, status="failed", output_path=None, error=message)
                    for path in files
                ], error=message)
            return "chat_processing_failed"
        statuses = {part["status"] for part in parts}
        if "failed" in statuses:
            return "chat_processing_failed"
        if statuses and statuses <= {"no_chat", "no_comments"}:
            return "chat_empty"
        return None

    def finish_captured_recording(files, reason):
        chat_outcome = finish_captured_chat(files)
        if cleanup_recording_artifacts:
            _cleanup_session_output_artifacts(
                output_path, part_num, files, chat_recorder, session_has_media=bool(files),
            )
        emit_recording_lifecycle("incomplete" if chat_outcome == "chat_processing_failed" else "ended",
                                 chat_outcome or reason, part=part_num, attempt=attempt, has_media=True)
        last_source = files[-1] if files else current_output
        if last_source:
            composite = os.path.splitext(last_source)[0] + "_with_chat.mp4"
            if os.path.isfile(composite):
                if chat_outcome is None:
                    print(f"\033[92m✓ Live recording saved to {composite}\033[0m\n")
                return composite
        return current_output

    try:
        if not direct_fallback_active and connection_policy.socks_proxy_url(declared_proxy):
            socks_bridge = connection_policy.open_recording_proxy_bridge(declared_proxy)
            if socks_bridge is not None:
                http_proxy = socks_bridge.proxy_url
                current_command = connection_policy.proxy_download_command(current_command, http_proxy)
                effective_declared_proxy = http_proxy
                capture_proxy = http_proxy

        if not channel_name and output_path:
            base_name = os.path.basename(output_path)
            if " - Live - " in base_name:
                channel_name = base_name.split(" - Live - ")[0]

        if runtime is None and output_path and recording_runtime is not None:
            try:
                try:
                    probe_bin = get_ffprobe_path()
                except (Exception, SystemExit):
                    probe_bin = "ffprobe"
                runtime = recording_runtime.RecordingRuntime(
                    channel_name, output_path,
                    ffprobe_bin=probe_bin, proxy=capture_proxy,
                    session_id=session_id, claim_capture=True)
                print(f"[RECORDING_SESSION] {runtime.session.journal_path}")
            except (FileExistsError, recording_sessions.SessionBusyError) as exc:
                print(f"Cannot start recording session: {exc}", file=sys.stderr)
                return False
            except Exception as exc:
                logger.warning("Could not initialize recording journal: %s", exc)

        def remember_part_duration(path):
            """Count each retained part once, including a part later renamed."""
            if (not min_duration_seconds or not max_reconnects or not (reconnect_budget_seconds or post_stream_check_seconds)
                    or not path):
                return
            identity = os.path.normcase(os.path.abspath(path))
            try:
                if not os.path.isfile(path):
                    return
                info = os.stat(path)
                if info.st_ino:
                    identity = (info.st_dev, info.st_ino)
                if not info.st_size or identity in part_durations:
                    return
                from lib import recording_runtime as recording_timing

                probe_bin = getattr(runtime, "ffprobe_bin", None)
                if not probe_bin:
                    try:
                        probe_bin = get_ffprobe_path()
                    except (Exception, SystemExit):
                        probe_bin = "ffprobe"
                session = runtime.session if runtime else None
                duration = recording_timing.recorded_media_duration_seconds(path, probe_bin)
                age = interval = None
                if session and duration is not None:
                    age = recording_timing.recorded_broadcast_age_seconds(session, path, duration)
                    interval = recording_timing.recorded_media_interval(session, path, duration)
                if duration is None and session:
                    duration = recording_timing.recorded_progress_duration_seconds(session, path)
                part_durations[identity] = (duration, interval, age)
            except Exception as exc:
                # Timing is advisory and must not turn saved media into a retry.
                part_durations[identity] = (None, None, None)
                logger.warning("Could not measure recording duration: %s", exc)

        def known_reconnect_duration():
            # Merge overlapping intervals when source timing is available.
            media = sum(duration for duration, interval, _ in part_durations.values()
                        if duration is not None and interval is None)
            covered_until = float("-inf")
            for start, end in sorted(interval for _, interval, _ in part_durations.values() if interval is not None):
                media += max(0, end - max(start, covered_until))
                covered_until = max(covered_until, end)
            broadcast_age = max((age for _, _, age in part_durations.values() if age is not None), default=0)
            return max(media, broadcast_age)

        try:
            record_chat = is_chat_recording_enabled(channel_name)
        except TypeError:
            record_chat = is_chat_recording_enabled()
        if not record_chat and channel_name:
            print("\033[93m  " + tr("Запись чата отключена для #{channel}.").format(channel=channel_name) + "\033[0m")
        gui_telemetry = os.environ.get("STREAMCHATRECORDER_NO_WINDOW") == "1"
        chat_saved_offset = 0

        def start_chat_capture():
            nonlocal chat_saved_offset
            raw_chat_path = os.path.splitext(output_path)[0] + "_chat.raw.jsonl"
            options = {}
            if runtime:
                options = {"session_id": runtime.session.data["session_id"], "clock_origin": {
                    "wall_time": runtime.session.data["created_wall_time"],
                    "monotonic_time": runtime.session.data["created_monotonic_time"]}}
            offset = chat_saved_offset + getattr(chat_recorder, "saved_messages_count", 0)
            if gui_telemetry:
                def report_chat_status(state, saved, archive):
                    print(f"[CHAT_STATUS] state={state} saved={offset + saved} archive={archive}", flush=True)
                options["status_callback"] = report_chat_status
            recorder = TwitchLiveChatRecorder(channel_name, raw_chat_path,
                proxy=None if direct_fallback_active else capture_proxy, **options)
            if runtime:
                runtime.set_chat(recorder)
            recorder.start()
            chat_saved_offset = offset
            print(f"\033[96m  Live chat recording active for #{channel_name}...\033[0m")
            return recorder

        if gui_telemetry:
            initial_chat = ("disabled" if record_chat is False else
                            "connecting" if channel_name and output_path and TwitchLiveChatRecorder else "unavailable")
            print(f"[CHAT_STATUS] state={initial_chat} saved=0 archive=unknown", flush=True)
        if channel_name and output_path and record_chat is not False and TwitchLiveChatRecorder:
            try:
                chat_recorder = start_chat_capture()
            except Exception as e:
                logger.warning(f"Could not start chat recorder: {e}")

        while True:
            attempt += 1
            sub_proc = None
            watchdog_stall = False
            failure_state = {"offline": False, "network_error": False, "has_media": session_has_media,
                             "confirmed_download_at": None, "part_has_media": False,
                             "part": part_num, "attempt": attempt}
            if channel_name and output_path and record_chat is not False and TwitchLiveChatRecorder:
                if chat_recorder is None or (chat_recorder.thread and not chat_recorder.thread.is_alive()):
                    try:
                        chat_recorder = start_chat_capture()
                    except Exception as e:
                        logger.warning(f"Could not restart chat recorder: {e}")
                        if gui_telemetry:
                            print(f"[CHAT_STATUS] state=unavailable saved={chat_saved_offset} archive=unknown", flush=True)
            try:
                # Stop flag watcher for graceful shutdown from GUI
                stop_key = session_id or (channel_name.lower() if channel_name else 'rec')
                stop_flag_file = os.path.join(tempfile.gettempdir(), f"stop_{stop_key}.flag")
                if os.path.isfile(stop_flag_file):
                    if attempt > 1 or os.environ.get("STREAMCHATRECORDER_NO_WINDOW") == "1":
                        raise KeyboardInterrupt
                    try:
                        os.remove(stop_flag_file)
                    except Exception:
                        pass

                is_headless = (
                    os.environ.get("STREAMCHATRECORDER_NO_WINDOW") == "1"
                    or not sys.stdin
                    or not getattr(sys.stdin, "isatty", lambda: False)()
                )
                cflags = 0x08000000 if (sys.platform == "win32" and is_headless) else 0
                if direct_fallback_active and runtime:
                    runtime.set_network_mode(direct=True)
                part_capture = runtime.start_segment(current_output,
                    reason="initial" if attempt == 1 else "network_retry", attempt=attempt) if runtime else None

                if direct_fallback_active:
                    current_command = connection_policy.direct_download_command(current_command)
                if session_has_media:
                    # Once any part exists, only our bounded reconnect window
                    # may wait offline; yt-dlp's internal --wait is unbounded.
                    current_command = strip_wait_for_video_flag(current_command)

                download_command = part_capture.command(current_command) if part_capture else current_command

                # Give yt-dlp and its FFmpeg child the same route.
                sub_env = connection_policy.download_environment(direct=direct_fallback_active, proxy_url=http_proxy)

                sub_proc = subprocess.Popen(
                    download_command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=cflags,
                    env=sub_env
                )
                stop_requested = False
                watchdog_stall = False
                stall_reason = "media_stall"
                process_stop_error = None

                def _kill_proc_tree(p):
                    nonlocal process_stop_error
                    try:
                        stop_recording_process(p)
                    except Exception as exc:
                        process_stop_error = exc

                def _drain_output(process=sub_proc, capture=part_capture, failure=failure_state):
                    _forward_recording_output(process, capture, failure)

                drain_thread = threading.Thread(target=_drain_output, daemon=True)
                drain_thread.start()

                def _stop_flag_watcher(process=sub_proc, flag_file=stop_flag_file, capture=part_capture, target_file=current_output):
                    nonlocal stop_requested, watchdog_stall, stall_reason
                    last_growth_time = time.monotonic()
                    last_known_size = 0
                    has_recorded_bytes = False
                    STALL_LIMIT = 35.0

                    cand_dir = os.path.dirname(os.path.abspath(target_file)) if target_file else None
                    cand_base = os.path.basename(target_file) if target_file else None
                    cand_prefix = os.path.splitext(cand_base)[0] if cand_base else None

                    while process.poll() is None:
                        if capture:
                            capture.sample()
                        if os.path.isfile(flag_file) or parent_monitor.exited():
                            stop_requested = True
                            if os.path.isfile(flag_file):
                                try:
                                    os.remove(flag_file)
                                except Exception:
                                    pass
                            _kill_proc_tree(process)
                            break
                        if failure_state.get("offline") and failure_state.get("has_media"):
                            _kill_proc_tree(process)
                            break

                        now = time.monotonic()
                        curr_size = 0
                        if target_file:
                            candidates = [
                                target_file,
                                target_file + ".part",
                            ]
                            if cand_prefix and cand_dir:
                                candidates.extend([
                                    os.path.join(cand_dir, f"{cand_prefix}.part"),
                                    os.path.join(cand_dir, f"{cand_prefix}.ts.part"),
                                    os.path.join(cand_dir, f"{cand_prefix}.mp4.part"),
                                ])
                            for cand in candidates:
                                try:
                                    if cand and os.path.isfile(cand):
                                        s = os.path.getsize(cand)
                                        if s > curr_size:
                                            curr_size = s
                                except OSError:
                                    pass

                        if curr_size > 1024 or failure_state.get("part_has_media"):
                            has_recorded_bytes = True
                        if curr_size > 1024:
                            failure_state["has_media"] = True
                            if not failure_state.get("recording_emitted"):
                                emit_recording_lifecycle("recording", "downloading", part=part_num,
                                                         attempt=attempt, has_media=True)
                                failure_state["recording_emitted"] = True

                        if curr_size > last_known_size:
                            last_known_size = curr_size
                            last_growth_time = now
                        elif has_recorded_bytes and not failure_state.get("offline"):
                            stall_duration = now - last_growth_time
                            if stall_duration >= STALL_LIMIT:
                                watchdog_stall = True
                                stall_reason = "media_stall"
                                print(f"\n\033[91m[WATCHDOG_STALL] part={part_num} stall_seconds={int(stall_duration)} size={curr_size} pid={process.pid}\033[0m")
                                print("\033[91m⚠ [WATCHDOG] " + tr("Зависание видеопотока (нет новых данных {seconds} с). Перезапуск захвата потока...").format(seconds=int(stall_duration)) + "\033[0m")
                                sys.stdout.flush()
                                emit_recording_lifecycle("checking", stall_reason, part=part_num,
                                                         attempt=attempt, has_media=failure_state.get("has_media", False))
                                _kill_proc_tree(process)
                                break

                        if runtime and gui_telemetry:
                            runtime.report_video_status(target_file, part_num, curr_size,
                                                        last_growth_time if last_known_size else None)

                        confirmed_at = failure_state.get("confirmed_download_at")
                        if not has_recorded_bytes and not failure_state.get("offline") and confirmed_at is not None and now - confirmed_at >= 60:
                            watchdog_stall, stall_reason = True, "startup_timeout"
                            emit_recording_lifecycle("checking", stall_reason, part=part_num,
                                                     attempt=attempt, has_media=failure_state.get("has_media", False))
                            _kill_proc_tree(process)
                            break

                        time.sleep(0.4)

                watcher_thread = threading.Thread(target=_stop_flag_watcher, daemon=True)
                watcher_thread.start()

                while True:
                    try:
                        sub_proc.wait(timeout=1)
                        break
                    except subprocess.TimeoutExpired:
                        if process_stop_error:
                            raise process_stop_error
                watcher_thread.join(timeout=1.0)
                drain_thread.join(timeout=1.0)
                if not stop_requested and parent_monitor.exited():
                    stop_requested = True
                session_has_media = session_has_media or failure_state.get("has_media", False)
                if watchdog_stall:
                    failure_state["offline"] = probe_recording_live_status(
                        channel_name, **connection_policy.recording_probe_options(direct_fallback_active, effective_declared_proxy)) == "offline"
                    if failure_state["offline"]:
                        emit_recording_lifecycle("reconnecting" if session_has_media else "waiting", "offline",
                                                 part=part_num, attempt=attempt, has_media=session_has_media)
                if part_capture:
                    part_capture.finish(sub_proc.returncode,
                                        reason="stopped" if stop_requested else
                                        ("offline" if failure_state.get("offline") else stall_reason if watchdog_stall else
                                         "completed" if sub_proc.returncode == 0 else
                                         "network_error" if failure_state.get("network_error") else "failed"))

                if stop_requested:
                    session_status = "stopped"
                    current_output = finalize_part_file(current_output)
                    if part_num > 1 and output_path and os.path.exists(output_path):
                        part1_path = next_part_path(output_path, 1)
                        if output_path != part1_path:
                            try:
                                os.replace(output_path, part1_path)
                                if runtime:
                                    runtime.rename(output_path, part1_path)
                            except Exception:
                                pass
                    previous_parts = collect_recorded_parts(output_path, part_num, current_output)
                    usable_parts = [path for path in previous_parts if os.path.getsize(path) > 1024]
                    if usable_parts:
                        current_output = usable_parts[-1]
                    has_video = bool(usable_parts)
                    if not has_video:
                        emit_recording_lifecycle("cancelled", "no_media", part=part_num, attempt=attempt,
                                                 has_media=session_has_media)
                        print("\n\033[93m" + tr("Ожидание или запись отменены. Видео не было записано.") + "\033[0m")
                        if chat_recorder:
                            try:
                                chat_recorder.stop()
                            except Exception:
                                pass
                        # Even a short chat log may contain unique messages.
                        # Only empty/invalid video output is eligible for cleanup.
                        for f in [current_output]:
                            if f and os.path.isfile(f) and os.path.getsize(f) < 1024:
                                try:
                                    os.remove(f)
                                except Exception:
                                    pass
                        if cleanup_recording_artifacts:
                            _cleanup_session_output_artifacts(
                                output_path, part_num, (), chat_recorder, session_has_media=False,
                            )
                        return None

                    print("\n\033[92m" + tr("Запись остановлена пользователем. Обработка чата...") + "\033[0m")
                    emit_recording_lifecycle("finalizing", "stopped", part=part_num, attempt=attempt, has_media=True)
                    return finish_captured_recording(usable_parts, "stopped")

                if sub_proc.returncode == 0 and not watchdog_stall:
                    finished_current = finalize_part_file(current_output)
                    if not finished_current or not os.path.isfile(finished_current) or os.path.getsize(finished_current) == 0:
                        raise RuntimeError("Downloader finished without producing recorded media")
                    current_output = finished_current
                    session_has_media = True
                    remember_part_duration(current_output)
                if (watchdog_stall or sub_proc.returncode != 0) and not (failure_state.get("offline") and session_has_media):
                    raise subprocess.CalledProcessError(sub_proc.returncode or 1, current_command)

                if failure_state.get("offline") and session_has_media:
                    finalized = finalize_part_file(current_output)
                    if finalized:
                        current_output = finalized
                        remember_part_duration(current_output)
                    else:
                        prior_files = collect_recorded_parts(output_path, part_num, current_output)
                        if prior_files:
                            current_output = prior_files[-1]
                            prior_match = re.search(r"_part(\d+)(?:\.[^.]+)?$", current_output)
                            part_num = int(prior_match.group(1)) if prior_match else 1
                    emit_recording_lifecycle("reconnecting", "offline", part=part_num, attempt=attempt, has_media=True)

                reconnects_used = 0
                while current_output and reconnects_used < max_reconnects:
                    known_duration = known_reconnect_duration()
                    is_short = bool(min_duration_seconds) and known_duration <= min_duration_seconds
                    budget = reconnect_budget_seconds if is_short else post_stream_check_seconds
                    if not budget:
                        break
                    reason = "short_stream" if is_short else "post_stream"

                    reconnects_used += 1
                    budget_minutes = max(1, int(budget // 60))
                    duration_note = tr(" (известная длительность ~{minutes} мин)").format(minutes=max(1, int(known_duration // 60))) if known_duration else ""
                    print(
                        "\n\033[93m  " + tr("Часть записи завершена{duration}. Проверка перезапуска до {minutes} мин ({attempt}/{maximum})...").format(duration=duration_note, minutes=budget_minutes, attempt=reconnects_used, maximum=max_reconnects) + "\033[0m"
                    )

                    part_num += 1
                    candidate_output = next_part_path(current_output, part_num)
                    reconnect_state = {"has_media": session_has_media, "attempt": attempt}
                    new_output, _ = wait_for_reconnect_and_record(
                        current_command, candidate_output, budget, reconnect_interval,
                        channel_name=channel_name, reason=reason, runtime=runtime,
                        direct_fallback=direct_fallback_active, lifecycle=reconnect_state,
                        session_id=session_id, parent_exited=parent_monitor.exited,
                    )
                    if new_output is None:
                        part_num -= 1
                        if reconnect_state.get("watchdog") and not reconnect_state.get("offline"):
                            watchdog_stall = True
                            stall_reason = reconnect_state["watchdog"]
                            failure_state.update(reconnect_state)
                            raise RuntimeError("Reconnect window expired without confirmed stream end")
                        print("\033[93m  No reconnect within the window — keeping what was recorded as final.\033[0m")
                        break

                    print(f"\033[92m  Streamer reconnected — resumed recording as part {part_num}.\033[0m")
                    current_output = new_output
                    current_command = set_output_path_arg(current_command, current_output)
                    remember_part_duration(current_output)
                    log_retry_event(log_label, attempt, success=True)
                    session_has_media = session_has_media or reconnect_state.get("has_media", False)
                    if reconnect_state.get("watchdog") and not reconnect_state.get("offline"):
                        watchdog_stall = True
                        stall_reason = reconnect_state["watchdog"]
                        failure_state.update(reconnect_state)
                        raise RuntimeError("Resumed recording stopped growing; stream end is unconfirmed")
                    if os.path.isfile(stop_flag_file) or parent_monitor.exited():
                        if os.path.isfile(stop_flag_file):
                            try:
                                os.remove(stop_flag_file)
                            except OSError:
                                pass
                        break

                if attempt > 1 or part_num > 1:
                    log_retry_event(log_label, attempt, success=True)
                    play_notification_sound()

                if part_num > 1:
                    first_part_display = os.path.basename(output_path) if output_path else None
                    if output_path and os.path.exists(output_path) and output_path != current_output:
                        renamed_first_path = next_part_path(output_path, 1)
                        try:
                            os.replace(output_path, renamed_first_path)
                            if runtime:
                                runtime.rename(output_path, renamed_first_path)
                            first_part_display = os.path.basename(renamed_first_path)
                        except Exception:
                            pass
                    print(
                        f"\n\033[93m  Recording split into {part_num} files"
                        + (f", starting {first_part_display}" if first_part_display else "")
                        + f", last one being {os.path.basename(current_output)} — "
                        f"you may want to concatenate them.\033[0m"
                    )
                emit_recording_lifecycle("finalizing", "completed", part=part_num, attempt=attempt,
                                         has_media=session_has_media)
                try:
                    finished_files = [next_part_path(output_path, i) for i in range(1, part_num + 1)] if part_num > 1 else [current_output]
                    report_av_length_mismatch(finished_files, log_label, attempt)
                except Exception:
                    pass  # an informational check must never turn a good recording into a retry

                current_output = finalize_part_file(current_output)
                session_status = "completed"
                return finish_captured_recording(collect_recorded_parts(output_path, part_num, current_output), "completed")
            except Exception as e:
                stop_recording_process(sub_proc)
                if part_capture:
                    part_capture.finish(reason="failed")
                if parent_monitor.exited():
                    raise KeyboardInterrupt

                is_unbounded_wait = any(arg == "--wait-for-video" or arg.startswith("--wait-for-video=")
                                        for arg in current_command)
                if not session_has_media and failure_state.get("offline") and not is_unbounded_wait:
                    session_status = "offline"
                    if chat_recorder:
                        try:
                            chat_recorder.stop()
                        except Exception:
                            pass
                    if cleanup_recording_artifacts:
                        _cleanup_session_output_artifacts(
                            output_path, part_num, (), chat_recorder, session_has_media=False,
                        )
                    emit_recording_lifecycle("ended", "offline", part=part_num, attempt=attempt, has_media=False)
                    print(
                        "\n\033[93m" + tr("Канал {channel} сейчас не в эфире. Для автоматического старта записи используйте режим «Ждать» (--wait).").format(channel=channel_name) + "\033[0m\n"
                    )
                    return False

                error_text = connection_policy.redact_proxy_credentials(str(e))
                log_retry_event(log_label, attempt, error_text)
                if max_attempts is not None and attempt >= max_attempts:
                    session_status = "incomplete"
                    emit_recording_lifecycle("finalizing", "retry_exhausted", part=part_num,
                                             attempt=attempt, has_media=session_has_media)
                    finalized = finalize_part_file(current_output)
                    if finalized:
                        current_output = finalized
                    if part_num > 1 and output_path and os.path.isfile(output_path):
                        renamed_first = next_part_path(output_path, 1)
                        if renamed_first != output_path and not os.path.exists(renamed_first):
                            os.rename(output_path, renamed_first)
                            if runtime:
                                runtime.rename(output_path, renamed_first)
                    files = collect_recorded_parts(output_path, part_num, current_output)
                    session_has_media = session_has_media or bool(files)
                    finish_captured_chat(files)
                    if cleanup_recording_artifacts:
                        _cleanup_session_output_artifacts(
                            output_path, part_num, files, chat_recorder, session_has_media=session_has_media,
                        )
                    emit_recording_lifecycle("incomplete", "retry_exhausted", part=part_num,
                                             attempt=attempt, has_media=session_has_media)
                    print(f"\n\033[91m✖ Giving up after {attempt} attempt(s): {error_text}\033[0m\n")
                    return False

                session_has_media = session_has_media or failure_state.get("has_media", False)
                if failure_state.get("offline"):
                    emit_recording_lifecycle("reconnecting" if session_has_media else "waiting", "offline",
                                             part=part_num, attempt=attempt, has_media=session_has_media)
                elif failure_state.get("network_error"):
                    emit_recording_lifecycle("network_error", "transport_error", part=part_num,
                                             attempt=attempt, has_media=session_has_media)
                    print(f"\n\033[91m[NETWORK_ERROR] attempt={attempt} max_attempts={max_attempts or 0} delay={delay} part={part_num}\033[0m")
                else:
                    emit_recording_lifecycle("checking", stall_reason if watchdog_stall else "retry", part=part_num,
                                             attempt=attempt, has_media=session_has_media)
                print(f"\033[93m⚠ yt-dlp exited unexpectedly on attempt {attempt}: {error_text}\033[0m")
                sys.stdout.flush()

                finalized = finalize_part_file(current_output)
                if finalized:
                    current_output = finalized
                had_recorded = bool(current_output and os.path.exists(current_output) and os.path.getsize(current_output) > 0)
                session_has_media = session_has_media or had_recorded
                if had_recorded:
                    remember_part_duration(current_output)
                    if part_num == 1 and output_path and os.path.exists(output_path):
                        part1_path = next_part_path(output_path, 1)
                        if output_path != part1_path:
                            try:
                                os.replace(output_path, part1_path)
                                if runtime:
                                    runtime.rename(output_path, part1_path)
                                if current_output == output_path:
                                    current_output = part1_path
                            except Exception:
                                pass
                    part_num += 1
                    new_output = next_part_path(output_path or current_output, part_num)
                    current_command = set_output_path_arg(current_command, new_output)
                    print("\033[93m  " + tr("Часть записи сохранена — следующая попытка пишет в {filename}").format(filename=os.path.basename(new_output)) + "\033[0m")
                    current_output = new_output
                    # Resume quickly since stream was live
                    delay = min(delay, 5)

                if attempt >= warn_after and not warned:
                    play_notification_sound(warning=True)
                    warned = True

                space_check_dir = os.path.dirname(current_output) if current_output else get_default_directory()
                free_bytes, is_low = check_disk_space(space_check_dir)
                if is_low:
                    print(f"\033[91m  Only {free_bytes / (1024 ** 3):.1f} GB free on {space_check_dir} — "
                          f"this may be why it's failing, not just the proxy.\033[0m")

                switched_to_direct = False
                proxy = None if direct_fallback_active else (
                    connection_policy.proxy_endpoint(declared_proxy) if declared_proxy is not None else capture_proxy)
                if proxy:
                    proxy_alive = is_proxy_reachable(proxy, timeout=1.0)
                    if not proxy_alive:
                        emit_recording_lifecycle("network_error", "transport_error", part=part_num,
                                                 attempt=attempt, has_media=session_has_media)
                    if (not failure_state["offline"] and not is_low) or not proxy_alive:
                        proxy_consecutive_failures += 1
                        status_note = tr("не отвечает ({attempt}/3)").format(attempt=proxy_consecutive_failures) if not proxy_alive else tr("неуспешные попытки передачи ({attempt}/3)").format(attempt=proxy_consecutive_failures)
                        print("\033[93m  " + tr("Прокси/VPN {host}:{port} {status}...").format(host=proxy[0], port=proxy[1], status=status_note) + "\033[0m")
                    else:
                        proxy_consecutive_failures = 0
                        print("\033[92m  " + tr("Прокси/VPN {host}:{port} доступен.").format(host=proxy[0], port=proxy[1]) + "\033[0m")

                    if proxy_consecutive_failures >= 3:
                        direct_fallback_active = True
                        http_proxy = None
                        effective_declared_proxy = ""
                        switched_to_direct = True
                        if socks_bridge is not None:
                            try:
                                socks_bridge.close()
                            except Exception:
                                pass
                            socks_bridge = None
                        current_command = connection_policy.direct_download_command(current_command)
                        if runtime:
                            runtime.set_network_mode(direct=True)
                        request_direct = getattr(chat_recorder, "request_direct_mode", None)
                        if callable(request_direct):
                            request_direct()
                        print(f"\n[DIRECT_FALLBACK] proxy_failures={proxy_consecutive_failures} part={part_num}")
                        print("\033[93m⚡ " + tr("[РЕЗЕРВ] Три ошибки записи через прокси. Пробуем прямое подключение к Twitch.") + "\033[0m")
                        sys.stdout.flush()
                else:
                    if not had_recorded:
                        print(f"\033[93m  Retrying in {delay}s in case it was a transient network/proxy hiccup... (Ctrl+C to cancel)\033[0m")

                retry_deadline = time.monotonic() + (0 if switched_to_direct else delay)
                while time.monotonic() < retry_deadline:
                    if os.path.isfile(stop_flag_file) or parent_monitor.exited():
                        raise KeyboardInterrupt
                    if proxy and not direct_fallback_active:
                        try:
                            with socket.create_connection(proxy, timeout=0.5):
                                break
                        except OSError:
                            pass
                    time.sleep(min(0.2, max(0, retry_deadline - time.monotonic())))
                delay = min(delay * 2, max_delay)

    except KeyboardInterrupt:
        stop_recording_process(sub_proc)
        session_status = "stopped"
        print("\n\033[93m  Recording stopped by user (Ctrl+C).\033[0m")
        finalized = finalize_part_file(current_output)
        if part_num > 1 and output_path and os.path.exists(output_path):
            part1_path = next_part_path(output_path, 1)
            if output_path != part1_path:
                try:
                    os.replace(output_path, part1_path)
                    if runtime:
                        runtime.rename(output_path, part1_path)
                except Exception:
                    pass
        files = collect_recorded_parts(output_path, part_num, finalized)
        current_output = files[-1] if files else None
        session_has_media = session_has_media or bool(files)
        emit_recording_lifecycle("finalizing" if files else "cancelled", "stopped" if files else "no_media",
                                 part=part_num, attempt=attempt, has_media=session_has_media)
        if files:
            return finish_captured_recording(files, "stopped")
        if chat_recorder:
            try:
                chat_recorder.stop()
            except Exception:
                pass
        if cleanup_recording_artifacts:
            _cleanup_session_output_artifacts(
                output_path, part_num, (), chat_recorder, session_has_media=False,
            )
        return None
    finally:
        if part_capture:
            part_capture.finish(reason="interrupted")
        if chat_recorder:
            try:
                chat_recorder.stop()
            except Exception:
                pass
        if runtime:
            runtime.finish(session_status)
        if socks_bridge is not None:
            try:
                socks_bridge.close()
            except Exception:
                pass
        parent_monitor.close()


def _session_uuid(value):
    try:
        return uuid.UUID(value).hex
    except ValueError as error:
        raise argparse.ArgumentTypeError(tr("Укажите UUID сессии записи.")) from error


def main_cli(argv=None):
    """Handle commands used by the recorder launcher."""
    if os.environ.get("STREAMCHATRECORDER_NO_WINDOW") == "1":
        restore_cli_output_streams(reconfigure_existing=True)
    parser = argparse.ArgumentParser(prog="StreamChatRecorder", description=tr("Запись прямых эфиров Twitch с возможностью сохранить чат."))
    parser.add_argument("--version", action="version", version=f"Stream & Chat Recorder {APP_VERSION}")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--record", metavar="CHANNEL", help=tr("Записать эфир по имени канала Twitch или ссылке."))
    action.add_argument("--process-session-id", type=_session_uuid, metavar="UUID",
                        help=tr("Обработать сохранённую сессию записи."))
    parser.add_argument("--record-session-id", type=_session_uuid, metavar="UUID", help=argparse.SUPPRESS)
    parser.add_argument("--record-direct", action="store_true", help=tr("Пропустить поиск прокси."))
    parser.add_argument("--record-quality", choices=recording_quality.RECORDING_QUALITIES,
                        help=tr("Предпочтительное разрешение эфира."))
    parser.add_argument("--skip-chat-gui", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--delete-source-after-chat", action="store_true",
                        help=tr("Удалить исходное видео без чата после успешного сведения."))
    parser.add_argument("--cleanup-recording-artifacts", action="store_true",
                        help=tr("Удалить логи и остаточные файлы из папки записи."))
    parser.add_argument("--output-dir", metavar="DIR", help=tr("Сохранить запись в папку DIR."))
    parser.add_argument("--wait", action="store_true", help=tr("Дождаться начала эфира."))
    args = parser.parse_args(argv)

    if not args.record and any((args.wait, args.record_direct, args.record_quality, args.record_session_id,
                                args.skip_chat_gui, args.output_dir,
                                args.delete_source_after_chat, args.cleanup_recording_artifacts)):
        parser.error(tr("Для параметров записи укажите --record CHANNEL."))
    try:
        if args.process_session_id:
            result = process_recording_session(args.process_session_id)
        elif args.record:
            result = quick_record_stream(
                args.record, skip_chat_gui=args.skip_chat_gui, output_dir=args.output_dir,
                wait=args.wait, session_id=args.record_session_id, direct=args.record_direct,
                quality=args.record_quality or recording_quality.DEFAULT_RECORDING_QUALITY,
                delete_source_after_chat=args.delete_source_after_chat,
                cleanup_recording_artifacts=args.cleanup_recording_artifacts,
            )
        else:
            parser.print_help()
            return 0
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        message = connection_policy.redact_proxy_credentials(str(error))
        print(tr("Ошибка записи: {error}").format(error=message), file=sys.stderr)
        return 1
    return int(result is False)


if __name__ == "__main__":
    raise SystemExit(main_cli())
