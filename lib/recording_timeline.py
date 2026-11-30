"""Observe media progress and choose an explicitly qualified chat timeline.

Network receipt is later than media production. Source UTC anchors take
precedence; local progress and file-growth observations remain estimates with
unknown transport latency, even when their timestamps are stored durably.
"""

import copy
import json
import math
import os
import re
import threading


_MEDIA_TIME = re.compile(r"(?:\btime|\bout_time)=(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")
_MEDIA_MICROSECONDS = re.compile(r"\bout_time_us=(-?\d+)")
_FLUSH_SECONDS = 10.0
_MAX_SAMPLES = 64


def _finite(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _normalized_wall(data, observation):
    """Keep a clock adjustment during capture from moving an earlier origin."""
    mono = _finite(observation.get("monotonic_time"))
    created_mono = _finite(data.get("created_monotonic_time"))
    created_wall = _finite(data.get("created_wall_time"))
    if mono is not None and created_mono is not None and created_wall is not None and mono >= created_mono:
        return created_wall + mono - created_mono
    return _finite(observation.get("wall_time"))


class SegmentObservation:
    """Sample one attempt; create before starting the downloader process.

    Files already present at construction are a baseline, not evidence that
    this attempt downloaded media. The caller owns polling/thread lifecycle.
    No recording, network request, or whole-file scan is started here.
    """

    def __init__(self, session, segment_id, output_path):
        self._lock = threading.RLock()
        self.session = session
        self.segment_id = segment_id
        self.output_path = os.path.abspath(os.fspath(output_path))
        base, _ = os.path.splitext(self.output_path)
        self._paths = list(dict.fromkeys((self.output_path, self.output_path + ".part",
                                         base + ".part", base + ".ts.part", base + ".mp4.part")))
        self._sizes = {}
        for path in self._paths:
            try:
                self._sizes[path] = os.path.getsize(path)
            except OSError:
                self._sizes[path] = 0
        self._timing = {"observation_schema_version": 1, "progress_samples": []}
        self._last_flush_mono = None
        self._last_elapsed = None

    def _now(self):
        return self.session.observe_clocks()

    def _first_media(self, wall, mono):
        first = self._timing.get("first_media")
        if first is not None:
            return False
        self._timing["first_media"] = {"wall_time": wall, "monotonic_time": mono}
        self.session.note_first_media(self.segment_id, wall_time=wall, monotonic_time=mono)
        return True

    def _store(self, mono, force=False):
        persist = force or self._last_flush_mono is None or mono - self._last_flush_mono >= _FLUSH_SECONDS
        self.session.update_segment_timing(self.segment_id, self._timing, persist=persist)
        if persist:
            self._last_flush_mono = mono

    def note_broadcast(self, stream_id, started_utc):
        """Retain validated metadata for the live broadcast of this part."""
        with self._lock:
            if "broadcast" not in self._timing:
                self._timing["broadcast"] = {"stream_id": stream_id, "started_utc": started_utc}
                _, mono = self._now()
                self._store(mono, force=True)

    def sample(self):
        """Observe actual newly written bytes, at the caller's polling rate."""
        with self._lock:
            self._sample()

    def _sample(self):
        wall, mono = self._now()
        changed = False
        first = False
        for path in self._paths:
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            previous = self._sizes.get(path, 0)
            self._sizes[path] = size
            if size <= previous or size <= 0:
                continue
            first = self._first_media(wall, mono) or first
            self._timing["last_file_growth"] = {
                "wall_time": wall, "monotonic_time": mono,
                "path": path, "bytes": size,
            }
            changed = True
        if changed:
            self._store(mono, force=first)

    def observe_line(self, line):
        """Accept FFmpeg media time; yt-dlp elapsed download time is not media."""
        with self._lock:
            self._observe_line(line)

    def _observe_line(self, line):
        elapsed = None
        match = _MEDIA_MICROSECONDS.search(line)
        try:
            if match:
                elapsed = int(match.group(1)) / 1_000_000.0
            else:
                match = _MEDIA_TIME.search(line)
                if match and int(match.group(2)) < 60 and float(match.group(3)) < 60:
                    elapsed = int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3))
        except (ValueError, OverflowError):
            return  # A malformed diagnostic is not usable timing evidence.
        if elapsed is None or not math.isfinite(elapsed) or elapsed <= 0:
            if "[download]" in line.lower():
                self.sample()
            return
        wall, mono = self._now()
        first = self._first_media(wall, mono)
        observation = {"wall_time": wall, "monotonic_time": mono, "media_elapsed_seconds": elapsed}
        if self._last_elapsed is not None and elapsed < self._last_elapsed - 0.25:
            self._timing["progress_discontinuity"] = True
        self._last_elapsed = elapsed
        samples = self._timing["progress_samples"]
        samples.append(observation)
        if len(samples) > _MAX_SAMPLES:
            del samples[:-_MAX_SAMPLES]
        candidate = _normalized_wall(self.session.data, observation) - elapsed
        best = self._timing.get("best_progress_sample")
        if best is None or candidate < _normalized_wall(self.session.data, best) - best["media_elapsed_seconds"]:
            self._timing["best_progress_sample"] = copy.deepcopy(observation)
        self._store(mono, force=first)

    def finish(self, media_duration=None, anchor=None):
        with self._lock:
            self.sample()
            wall, mono = self._now()
            duration = _finite(media_duration)
            if duration is not None and duration > 0:
                self._timing["media_duration_seconds"] = duration
            if isinstance(anchor, dict):
                try:
                    json.dumps(anchor, allow_nan=False)
                except (TypeError, ValueError):
                    self._timing["source_probe"] = {"status": "invalid", "reason": "Non-finite or invalid source timestamp evidence"}
                else:
                    self._timing["source_probe"] = copy.deepcopy(anchor)
                    if _finite(anchor.get("video_start_utc")) is not None:
                        self._timing["source_anchor"] = copy.deepcopy(anchor)
            self._timing["observations_ended"] = {"wall_time": wall, "monotonic_time": mono}
            self._store(mono, force=True)


def _segment_for_video(data, video_path):
    path = os.path.normcase(os.path.abspath(os.fspath(video_path)))
    matches = []
    for segment in data.get("segments", []):
        if not isinstance(segment, dict):
            continue
        aliases = segment.get("aliases", [])
        if not isinstance(aliases, list):
            aliases = []
        aliases = aliases + [segment.get("path")]
        # Interrupted recordings can be resumed before their .part media has
        # been finalized. Match only the same deterministic partial names used
        # by the observer/finalizer, never a loose basename or prefix.
        candidates = []
        for alias in aliases:
            if not isinstance(alias, str):
                continue
            candidates.append(alias)
            if not alias.lower().endswith(".part"):
                base, _ = os.path.splitext(alias)
                candidates.extend((alias + ".part", base + ".part",
                                   base + ".ts.part", base + ".mp4.part"))
        timing = segment.get("timing")
        growth = timing.get("last_file_growth") if isinstance(timing, dict) else None
        if isinstance(growth, dict) and isinstance(growth.get("path"), str):
            candidates.append(growth["path"])
        if any(os.path.normcase(os.path.abspath(alias)) == path for alias in candidates):
            matches.append(segment)
    for segment in reversed(matches):
        if segment.get("timing"):
            return segment
    return matches[-1] if matches else None


def _timing_for_recorded_part(session, path):
    data = session.snapshot() if hasattr(session, "snapshot") else session
    if not isinstance(data, dict) or not path:
        return {}
    part = _segment_for_video(data, path)
    timing = part.get("timing") if part else None
    return timing if isinstance(timing, dict) else {}


def recorded_progress_duration_seconds(session, path):
    """Use part media time as a fallback when the saved file cannot be probed."""
    timing = _timing_for_recorded_part(session, path)
    duration = _finite(timing.get("media_duration_seconds"))
    if duration is not None and duration > 0:
        return duration
    if timing.get("progress_discontinuity"):
        return None
    samples = timing.get("progress_samples")
    if not isinstance(samples, list):
        return None
    durations = [_finite(sample.get("media_elapsed_seconds"))
                 for sample in samples if isinstance(sample, dict)]
    return max((duration for duration in durations if duration is not None and duration > 0), default=None)


def _source_media_interval(timing, media_duration):
    duration = _finite(media_duration)
    if duration is None or duration <= 0 or timing.get("progress_discontinuity"):
        return None
    anchor = timing.get("source_anchor")
    if not isinstance(anchor, dict) or anchor.get("method") != "hls_pdt_packet_match":
        return None
    origin = _finite(anchor.get("video_start_utc"))
    end = _finite(origin + duration) if origin is not None else None
    return (origin, end) if end is not None else None


def recorded_media_interval(session, path, measured_duration):
    """Approximate coverage on the source clock for a measured media part."""
    return _source_media_interval(_timing_for_recorded_part(session, path), measured_duration)


def recorded_broadcast_age_seconds(session, path, media_duration):
    """Estimate broadcast age at the end of a measured, source-anchored part."""
    timing = _timing_for_recorded_part(session, path)
    interval = _source_media_interval(timing, media_duration)
    broadcast = timing.get("broadcast")
    if interval is None or not isinstance(broadcast, dict):
        return None
    started = _finite(broadcast.get("started_utc"))
    if started is None or started <= 0 or interval[0] < started:
        return None
    return _finite(interval[1] - started)


def resolve_video_timing(session_or_dict, video_path, duration, legacy_mtime=None):
    """Resolve the UTC at output timeline zero, retaining its evidence quality.

    Stored source anchors already refer to FORMAT/output timeline zero, rather
    than the first video frame. Estimates cannot establish transport latency.
    ``None`` origin means no usable evidence; the caller decides whether to skip.
    """
    data = session_or_dict.snapshot() if hasattr(session_or_dict, "snapshot") else session_or_dict
    data = data if isinstance(data, dict) else {}
    session_id = data.get("session_id")
    segment = _segment_for_video(data, video_path)
    timing = segment.get("timing", {}) if segment else {}
    timing = timing if isinstance(timing, dict) else {}
    duration = _finite(duration)
    result = {"start_wall_time": None, "method": "unavailable", "confidence": "unknown",
              "uncertainty_seconds": None, "warning": None, "session_id": session_id}
    anchor = timing.get("source_anchor")
    if isinstance(anchor, dict):
        start = _finite(anchor.get("video_start_utc"))
        if start is not None:
            uncertainty = _finite(anchor.get("uncertainty_seconds"))
            result.update(start_wall_time=start, method=anchor.get("method") or "source_timestamp",
                          confidence="high", uncertainty_seconds=uncertainty if uncertainty is not None and uncertainty >= 0 else None,
                          warning=anchor.get("warning"))
            if timing.get("progress_discontinuity"):
                result["confidence"] = "initial_anchor_only"
                result["warning"] = ((result["warning"] or "") +
                    " Media progress reset within this part; the source anchor confirms its beginning, not synchronization after an internal gap.").strip()
            return result
    warning = "Estimated from local observations; transport latency and initial local-clock bias are unknown."
    created_wall = _finite(data.get("created_wall_time"))
    created_monotonic = _finite(data.get("created_monotonic_time"))
    origin = None
    if created_wall is not None and created_monotonic is not None:
        origin = {"wall_time": created_wall, "monotonic_time": created_monotonic}
    if data.get("clock_events"):
        warning += " A wall-clock change was detected; observations use the session's monotonic clock."
    if data.get("from_start"):
        warning += " Recording from stream start has no source UTC anchor; receipt time cannot identify historical media start."
    else:
        samples = timing.get("progress_samples", [])
        samples = samples if isinstance(samples, list) else []
        if isinstance(timing.get("best_progress_sample"), dict):
            samples = samples + [timing["best_progress_sample"]]
        candidates = []
        for sample in samples:
            if not isinstance(sample, dict):
                continue
            elapsed = _finite(sample.get("media_elapsed_seconds"))
            wall = _normalized_wall(data, sample)
            if elapsed is None or elapsed <= 0 or wall is None:
                continue
            # An unnormalized input timestamp is not a relative output time.
            if duration is not None and duration > 0 and elapsed > duration + max(5, duration * 0.01):
                continue
            candidates.append(wall - elapsed)
        if candidates and not timing.get("progress_discontinuity"):
            result.update(start_wall_time=min(candidates), method="observed_media_progress",
                          confidence="estimated", warning=warning, local_clock_origin=origin)
            return result
        if timing.get("progress_discontinuity"):
            warning += " Media progress reset; a single progress origin was not used."
        growth = timing.get("last_file_growth")
        if isinstance(growth, dict) and duration is not None and duration > 0:
            wall = _normalized_wall(data, growth)
            if wall is not None:
                result.update(start_wall_time=wall - duration, method="observed_last_growth",
                              confidence="estimated", warning=warning, local_clock_origin=origin)
                return result
    mtime = _finite(legacy_mtime)
    if mtime is not None and duration is not None and duration > 0:
        result.update(start_wall_time=mtime - duration, method="legacy_mtime",
                      confidence="low", warning=warning + " Falling back to file modification time minus duration.")
    else:
        result["warning"] = warning + " No usable timeline origin was found."
    return result
