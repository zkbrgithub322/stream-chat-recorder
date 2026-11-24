"""Connect recording processes to durable observations without owning processes."""
import json
import logging
import os
import shutil
import subprocess
import time

from .recording_session import RecordingSession
from .recording_timeline import (SegmentObservation, _finite, recorded_broadcast_age_seconds, recorded_media_interval,
                                 recorded_progress_duration_seconds, resolve_video_timing)
from .media_timeline import SOURCE_MARKER, SegmentTimingProbe, instrument_download_command


logger = logging.getLogger("stream_chat_recorder.session")
BROADCAST_MARKER = "__VODRECOVERY_BROADCAST__"


def recorded_media_duration_seconds(path, ffprobe_bin="ffprobe", *, session=None, timeout=4.0):
    """Read playable duration from a closed local output with bounded probing."""
    if not path or not os.path.isfile(path) or str(path).lower().endswith(".ytdl"):
        return None
    try:
        command = [ffprobe_bin, "-v", "error", "-protocol_whitelist", "file",
                   "-show_entries", "format=duration:stream=codec_type,duration:stream_disposition=attached_pic",
                   "-of", "json", os.path.abspath(path)]
        result = subprocess.run(command, check=True, capture_output=True, timeout=timeout,
                                creationflags=0x08000000 if os.name == "nt" else 0)
        metadata = json.loads(result.stdout)
        streams = [stream for stream in metadata.get("streams", [])
                   if stream.get("codec_type") in {"video", "audio"}
                   and not stream.get("disposition", {}).get("attached_pic")]
        for kind in ("video", "audio"):
            for stream in streams:
                if stream["codec_type"] == kind:
                    duration = _finite(stream.get("duration"))
                    if duration is not None and duration > 0:
                        return duration
        if streams:
            duration = _finite(metadata.get("format", {}).get("duration"))
            if duration is not None and duration > 0:
                return duration
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError):
        pass
    return recorded_progress_duration_seconds(session, path)


class RecordingRuntime:
    def __init__(self, channel, output_path, ffprobe_bin="ffprobe",
                 proxy=None, directory=None, *, session_id=None, claim_capture=False):
        self.session = RecordingSession(channel, output_path, directory=directory, session_id=session_id,
                                        claim_capture=claim_capture)
        self.ffprobe_bin = ffprobe_bin
        self.proxy = proxy
        self.direct_mode = False
        self._video_status_target = None
        self._video_status_at = 0.0
        self._video_disk_directory = None
        self._video_disk_at = 0.0
        self._video_free_bytes = "unknown"

    def report_video_status(self, output_path, part, size, last_growth_at):
        """Publish the watchdog's file observations and sample the output volume."""
        if not output_path:
            return
        now = time.monotonic()
        target = os.path.normcase(os.path.abspath(output_path)), part
        if target == self._video_status_target and now - self._video_status_at < 2.0:
            return
        self._video_status_target = target
        self._video_status_at = now

        directory = os.path.dirname(target[0])
        if directory != self._video_disk_directory or now - self._video_disk_at >= 10.0:
            self._video_disk_directory = directory
            self._video_disk_at = now
            try:
                self._video_free_bytes = shutil.disk_usage(directory).free
            except OSError:
                self._video_free_bytes = "unknown"

        age = "unknown" if last_growth_at is None else max(0, int(now - last_growth_at))
        try:
            print(f"[VIDEO_STATUS] part={part} bytes={size} age={age} free={self._video_free_bytes}", flush=True)
        except OSError:
            logger.debug("Could not publish video status", exc_info=True)

    def set_network_mode(self, direct=False):
        """Apply the downloader's route to timing probes created for next parts."""
        self.direct_mode = bool(direct)
        if self.direct_mode:
            self.proxy = None

    def set_chat(self, recorder):
        self.session.set_chat_paths(recorder.raw_log_path,
                                    getattr(recorder, "backup_raw_log_path", None))

    def start_segment(self, path, reason="initial", attempt=1):
        return PartCapture(self, path, reason, attempt)

    def rename(self, old_path, new_path):
        self.session.rename_segment(old_path, new_path)

    def finish(self, status):
        self.session.finish(status)


class PartCapture:
    def __init__(self, runtime, path, reason, attempt):
        self.runtime = runtime
        self.segment_id = runtime.session.begin_segment(path, reason=reason, attempt=attempt)
        self.observation = SegmentObservation(runtime.session, self.segment_id, path)
        self.probe = SegmentTimingProbe(path, ffprobe_bin=runtime.ffprobe_bin,
                                       proxy=runtime.proxy, direct=runtime.direct_mode)
        self.finished = False

    def command(self, command):
        command = instrument_download_command(command)
        if not any(BROADCAST_MARKER in str(arg) for arg in command):
            command += ["--print", f"before_dl:{BROADCAST_MARKER}%(.{{extractor_key,id,is_live,timestamp}})j"]
        return command

    def observe_line(self, line):
        position = line.find(BROADCAST_MARKER)
        if position >= 0:
            if not self.finished:
                self._observe_broadcast(line[position + len(BROADCAST_MARKER):])
            return True
        if self.finished:
            return SOURCE_MARKER in line
        # Source URLs contain temporary credentials. Consume before any logger.
        if self.probe.observe_log_line(line):
            return True
        self.observation.observe_line(line)
        return False

    def _observe_broadcast(self, payload):
        try:
            metadata = json.loads(payload)
        except ValueError:
            return
        if (not isinstance(metadata, dict) or metadata.get("extractor_key") != "TwitchStream"
                or metadata.get("is_live") is not True):
            return
        stream_id = metadata.get("id")
        started = _finite(metadata.get("timestamp"))
        if isinstance(stream_id, str) and stream_id.isascii() and stream_id.isdecimal() and started is not None and started > 0:
            self.observation.note_broadcast(stream_id, started)

    def sample(self):
        if not self.finished:
            self.observation.sample()

    def finish(self, returncode=None, reason="completed", path=None):
        if self.finished:
            return
        self.sample()
        anchor = self.probe.finish(timeout=2.0)
        self.observation.finish(anchor=anchor)
        self.runtime.session.finish_segment(self.segment_id, path=path,
                                            returncode=returncode, reason=reason)
        self.finished = True
