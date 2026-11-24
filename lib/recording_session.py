"""Durable observations for one recording session and its media parts.

The journal records observations, not an inferred video-to-chat offset. In
particular, process launch and first downloaded bytes do not prove when the
streamer's media was produced. Wall and monotonic clocks are both retained so
an operating-system clock adjustment is visible to later synchronization code.
"""

from lib.i18n import tr

import copy
import errno
import json
import logging
import math
import os
import sys
import tempfile
import threading
import time
import uuid


from lib.app_paths import data_dir

logger = logging.getLogger("stream_chat_recorder.session")
SCHEMA_VERSION = 1


class SessionBusyError(ValueError):
    """Another capture or recovery owns the session."""


def normalize_session_id(value):
    try:
        return uuid.UUID(str(value)).hex
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid recording session UUID") from exc


def open_session_lease(journal_path, *, create=False):
    """Hold a nonblocking OS lock until the returned stream is closed."""
    lock_path = os.path.splitext(journal_path)[0] + ".lock"
    stream = open(lock_path, "a+b" if create else "r+b")
    try:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException as exc:
        stream.close()
        if isinstance(exc, OSError) and exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            raise SessionBusyError(tr("Сессия занята записью или обработкой.")) from exc
        raise
    return stream


def write_session_json(path, data):
    """Atomically publish a journal or recovery snapshot in its own directory."""
    directory = os.path.dirname(path)
    temporary_path = None
    try:
        os.makedirs(directory, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory,
                                         prefix=".session_", suffix=".tmp", delete=False) as stream:
            temporary_path = stream.name
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
        temporary_path = None
    finally:
        if temporary_path:
            try:
                os.remove(temporary_path)
            except OSError as exc:
                logger.warning("Could not remove incomplete session snapshot %s: %s", temporary_path, exc)


def get_session_directory():
    return str(data_dir() / "logs" / "recording_sessions")


def _path(path):
    return os.path.normpath(os.path.abspath(os.fspath(path))) if path is not None else None


def _same_path(first, second):
    return os.path.normcase(_path(first)) == os.path.normcase(_path(second))


def load_session(path):
    """Read a journal without changing it or reviving its process/clock state.

    A stored monotonic value is meaningful only within that recorded clock
    epoch; this function intentionally returns data rather than a live recorder.
    Malformed or future-schema documents are rejected for the caller to handle.
    """
    with open(path, "r", encoding="utf-8") as stream:
        data = json.load(stream)
    # json.load accepts NaN/Infinity by default, but timing must never consume
    # them (including values nested in future optional evidence).
    try:
        json.dumps(data, allow_nan=False)
    except (ValueError, TypeError) as exc:
        raise ValueError("Invalid non-finite recording session evidence") from exc
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("Unsupported recording session schema")
    if not isinstance(data.get("session_id"), str) or not data["session_id"]:
        raise ValueError("Recording session has no identifier")
    if not isinstance(data.get("segments"), list):
        raise ValueError("Recording session has no segment list")
    seen_ids = set()
    for segment in data["segments"]:
        if (not isinstance(segment, dict) or not isinstance(segment.get("segment_id"), str)
                or not isinstance(segment.get("path"), str)
                or not isinstance(segment.get("aliases"), list)
                or not all(isinstance(alias, str) for alias in segment["aliases"])):
            raise ValueError("Invalid recording session segment")
        if segment["segment_id"] in seen_ids:
            raise ValueError("Duplicate recording segment identifier")
        seen_ids.add(segment["segment_id"])
    return data


class RecordingSession:
    """Thread-safe journal snapshots; persistence failures never stop capture.

    ``data`` is available for inspection; use ``snapshot`` when another thread
    may be updating it. Mutators persist complete snapshots atomically in the
    archive directory and never open a media file or a raw-chat file for writing.
    """

    def __init__(self, channel, output_path, raw_chat_path=None, backup_chat_path=None,
                 from_start=False, clock=time.time, monotonic=time.monotonic,
                 directory=None, session_id=None, claim_capture=False):
        self._lock = threading.RLock()
        self._clock = clock
        self._monotonic = monotonic
        self.directory = _path(directory if directory is not None else get_session_directory())
        explicit_id = session_id is not None
        session_id = normalize_session_id(session_id) if explicit_id else uuid.uuid4().hex
        self.journal_path = os.path.join(self.directory, session_id + ".json")
        self.last_error = None
        self._capture_lease = None
        wall, mono = self._read_clocks()
        self._clock_offset = wall - mono
        self.data = {
            "schema_version": SCHEMA_VERSION,
            "session_id": session_id,
            "channel": str(channel or "").lower().lstrip("#"),
            "output_path": _path(output_path),
            "raw_chat_path": _path(raw_chat_path),
            "backup_chat_path": _path(backup_chat_path),
            "from_start": bool(from_start),
            "status": "recording",
            "created_wall_time": wall,
            "created_monotonic_time": mono,
            "ended_wall_time": None,
            "ended_monotonic_time": None,
            "clock_events": [],
            "segments": [],
        }
        lease = None
        try:
            if explicit_id or claim_capture:
                os.makedirs(self.directory, exist_ok=True)
                lease = open_session_lease(self.journal_path, create=True)
            if os.path.lexists(self.journal_path):
                raise FileExistsError(f"Recording session already exists: {session_id}")
            if claim_capture:
                self.data["capture_lease"] = True
            self.save()
            if claim_capture:
                self._capture_lease = lease
                lease = None
        finally:
            if lease is not None:
                lease.close()

    @staticmethod
    def load(path):
        return load_session(path)

    def snapshot(self):
        with self._lock:
            return copy.deepcopy(self.data)

    def _read_clocks(self, wall_time=None, monotonic_time=None):
        wall = float(self._clock() if wall_time is None else wall_time)
        mono = float(self._monotonic() if monotonic_time is None else monotonic_time)
        if not math.isfinite(wall) or not math.isfinite(mono):
            raise ValueError("Recording clock observations must be finite")
        return wall, mono

    def _observe_clocks(self, wall_time=None, monotonic_time=None):
        wall, mono = self._read_clocks(wall_time, monotonic_time)
        offset = wall - mono
        if abs(offset - self._clock_offset) >= 1.0:
            self.data["clock_events"].append({
                "event": "wall_clock_jump",
                "wall_time": wall,
                "monotonic_time": mono,
                "offset_change_seconds": offset - self._clock_offset,
            })
            self._clock_offset = offset
        return wall, mono

    def observe_clocks(self):
        """Sample both clocks and retain jump evidence for the next snapshot."""
        with self._lock:
            return self._observe_clocks()

    def save(self):
        """Persist a complete snapshot, returning False on archive I/O failure."""
        with self._lock:
            try:
                write_session_json(self.journal_path, self.data)
                self.last_error = None
                return True
            except (OSError, ValueError, TypeError) as exc:
                self.last_error = str(exc)
                logger.warning("Could not save recording session %s: %s", self.journal_path, exc)
                return False

    def _segment(self, segment_id):
        for segment in self.data["segments"]:
            if segment["segment_id"] == segment_id:
                return segment
        raise KeyError(f"Unknown recording segment: {segment_id}")

    def begin_segment(self, path, reason="initial", attempt=1):
        """Register a process attempt; this timestamp is not a media origin."""
        path = _path(path)
        if path is None:
            raise ValueError("A recording segment requires an output path")
        with self._lock:
            wall, mono = self._observe_clocks()
            segment_id = uuid.uuid4().hex
            self.data["segments"].append({
                "segment_id": segment_id,
                "path": path,
                "aliases": [path],
                "reason": str(reason),
                "attempt": int(attempt),
                "status": "recording",
                "started_wall_time": wall,
                "started_monotonic_time": mono,
                "first_media_wall_time": None,
                "first_media_monotonic_time": None,
                "ended_wall_time": None,
                "ended_monotonic_time": None,
                "returncode": None,
                "end_reason": None,
            })
            self.save()
            return segment_id

    def note_first_media(self, segment_id, wall_time=None, monotonic_time=None):
        """Record first observed bytes/progress, once, without guessing lag."""
        with self._lock:
            segment = self._segment(segment_id)
            if segment["first_media_wall_time"] is not None:
                return
            wall, mono = self._observe_clocks(wall_time, monotonic_time)
            segment["first_media_wall_time"] = wall
            segment["first_media_monotonic_time"] = mono
            self.save()

    def finish_segment(self, segment_id, path=None, returncode=None, reason="completed"):
        with self._lock:
            segment = self._segment(segment_id)
            if path is not None:
                self._rename_segment(segment, path)
            if segment["ended_wall_time"] is None:
                wall, mono = self._observe_clocks()
                segment["ended_wall_time"] = wall
                segment["ended_monotonic_time"] = mono
            segment["returncode"] = returncode
            segment["end_reason"] = str(reason)
            segment["status"] = "completed" if reason == "completed" and returncode in (None, 0) else str(reason)
            self.save()

    def _rename_segment(self, segment, new_path):
        new_path = _path(new_path)
        if new_path is None:
            raise ValueError("A recording segment requires an output path")
        if not any(_same_path(alias, new_path) for alias in segment["aliases"]):
            segment["aliases"].append(new_path)
        segment["path"] = new_path

    def rename_segment(self, old_path, new_path):
        """Associate a final/part1 name; never rename or edit the media itself."""
        with self._lock:
            changed = False
            for segment in self.data["segments"]:
                if any(_same_path(alias, old_path) for alias in segment["aliases"]):
                    self._rename_segment(segment, new_path)
                    changed = True
            if changed:
                self.save()
            return changed

    def segment_for_path(self, path):
        """Return the latest matching attempt, retaining earlier failed attempts."""
        with self._lock:
            for segment in reversed(self.data["segments"]):
                if any(_same_path(alias, path) for alias in segment["aliases"]):
                    return copy.deepcopy(segment)
        return None

    def set_chat_paths(self, raw_chat_path=None, backup_chat_path=None):
        """Capture archive references if the IRC recorder starts after the session."""
        with self._lock:
            self.data["raw_chat_path"] = _path(raw_chat_path)
            self.data["backup_chat_path"] = _path(backup_chat_path)
            self.save()

    def update_segment_timing(self, segment_id, timing, persist=True):
        """Store optional synchronization evidence without changing media.

        ``persist=False`` permits a sampler to update memory frequently and
        flush at a bounded rate. Finalization must always persist its snapshot.
        """
        if not isinstance(timing, dict):
            raise ValueError("Segment timing evidence must be an object")
        json.dumps(timing, allow_nan=False)
        with self._lock:
            self._segment(segment_id)["timing"] = copy.deepcopy(timing)
            if persist:
                return self.save()
            return True

    def note_processing_result(self, status, parts=(), error=None):
        """Record the first post-processing outcome alongside capture data."""
        if status not in {"ready", "error"}:
            raise ValueError("Invalid initial processing result")
        with self._lock:
            wall, _ = self._read_clocks()
            self.data["processing"] = {"status": status, "parts": copy.deepcopy(list(parts)),
                                       "error": error, "ended_wall_time": wall}
            return self.save()

    def finish(self, status="completed"):
        with self._lock:
            try:
                if self.data["ended_wall_time"] is None:
                    wall, mono = self._observe_clocks()
                    self.data["ended_wall_time"] = wall
                    self.data["ended_monotonic_time"] = mono
                    for segment in self.data["segments"]:
                        if segment["ended_wall_time"] is None:
                            segment.update(ended_wall_time=wall, ended_monotonic_time=mono,
                                           status="interrupted", end_reason="session_" + str(status))
                self.data["status"] = str(status)
                self.save()
            finally:
                if self._capture_lease is not None:
                    self._capture_lease.close()
                    self._capture_lease = None
