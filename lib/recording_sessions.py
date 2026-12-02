"""Read recording history and coordinate recovery of exact session UUIDs."""

from lib.i18n import tr

import json
import os
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .recording_session import (
    SessionBusyError,
    get_session_directory,
    load_session,
    normalize_session_id,
    open_session_lease,
    write_session_json,
)


_MEDIA_SUFFIXES = {".mp4", ".mkv", ".mov", ".avi", ".ts", ".m2ts", ".flv", ".webm", ".m4v"}


def _directory(directory):
    return Path(directory if directory is not None else get_session_directory()).absolute()


def _path_key(path):
    return os.path.normcase(os.path.realpath(path))


def _absolute_path(path):
    return isinstance(path, str) and "\0" not in path and os.path.isabs(path)


def _media_path(path):
    if not _absolute_path(path):
        return False
    base, suffix = os.path.splitext(path.lower())
    if suffix == ".part":
        return os.path.splitext(base)[1] in _MEDIA_SUFFIXES | {""}
    return suffix in _MEDIA_SUFFIXES


def _nonempty_file(path):
    try:
        return os.path.isfile(path) and os.path.getsize(path) > 0
    except OSError:
        return False


def _recorded_segment_paths(segment):
    paths = [segment["path"], *reversed(segment["aliases"])]
    timing = segment.get("timing")
    growth = timing.get("last_file_growth") if isinstance(timing, dict) else None
    if isinstance(growth, dict):
        paths.append(growth.get("path"))
    return [path for path in paths if _media_path(path)]


def _segment_candidates(segment):
    paths = _recorded_segment_paths(segment)
    partials = []
    for path in paths:
        base, suffix = os.path.splitext(path)
        if suffix.lower() != ".part":
            partials.extend((path + ".part", base + ".part", base + ".ts.part", base + ".mp4.part"))
    return list(dict.fromkeys(paths + [path for path in partials if _media_path(path)]))


def _resolved_parts(data):
    return [(segment, next((path for path in _segment_candidates(segment) if _nonempty_file(path)), None))
            for segment in data["segments"]]


def _unique_paths(paths):
    unique = {}
    for path in paths:
        unique.setdefault(_path_key(path), path)
    return list(unique.values())


def session_media_paths(data):
    """Resolve existing media from this journal's exact paths and partial names."""
    return _unique_paths(path for _, path in _resolved_parts(data) if path)


def _recorded_chat_paths(data):
    return [path for path in (data.get("raw_chat_path"), data.get("backup_chat_path"))
            if _absolute_path(path) and path.lower().endswith(".raw.jsonl")]


def session_chat_paths(data):
    return _unique_paths(path for path in _recorded_chat_paths(data) if _nonempty_file(path))


def _load_journal(path, session_id):
    data = load_session(path)
    if normalize_session_id(data["session_id"]) != session_id:
        raise ValueError(tr("UUID файла не совпадает с UUID журнала."))
    return data


def _catalog(directory):
    try:
        paths = list(directory.iterdir())
    except FileNotFoundError:
        return {}
    entries = {}
    for path in paths:
        if path.suffix.lower() != ".json" or len(path.stem) != 32 or not path.is_file():
            continue
        try:
            session_id = normalize_session_id(path.stem)
        except ValueError:
            continue
        try:
            data = _load_journal(path, session_id)
        except (OSError, ValueError) as exc:
            entries[session_id] = (path, None, str(exc))
        else:
            entries[session_id] = (path, data, None)
    return entries


def _owned_path_keys(data):
    paths = {_path_key(path) for segment in data["segments"] for path in _recorded_segment_paths(segment)}
    paths.update(_path_key(path) for path in session_media_paths(data))
    paths.update(_path_key(path) for path in _recorded_chat_paths(data))
    return paths


def _path_owners(entries):
    owners = {}
    for session_id, (_, data, _) in entries.items():
        if data is not None:
            for path in _owned_path_keys(data):
                owners.setdefault(path, set()).add(session_id)
    return owners


def _ownership_conflict(session_id, data, owners):
    return any(owners.get(path, set()) - {session_id} for path in _owned_path_keys(data))


def _recovery_path(journal_path):
    return Path(journal_path).with_suffix(".recovery.json")


def _read_recovery(journal_path, session_id):
    try:
        data = json.loads(_recovery_path(journal_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (isinstance(data, dict) and data.get("session_id") == session_id
            and data.get("status") in ("retry", "recovered", "skipped", "error")
            and isinstance(data.get("parts"), list)):
        return data
    return None


def _lease_state(path):
    try:
        with open_session_lease(path):
            return "free"
    except FileNotFoundError:
        return "missing"
    except SessionBusyError:
        return "busy"
    except OSError:
        return "unknown"


def _media_open(path):
    """Check for an open Windows media handle without changing the file."""
    if os.name != "nt":
        return True  # An abandoned capture needs a verified local file check.
    import _winapi
    try:
        handle = _winapi.CreateFile(path, 0x80000000, 0, 0, 3, 0x80, 0)
    except OSError:
        return True
    _winapi.CloseHandle(handle)
    return False


def _verified_combined_outputs(recovery):
    if not isinstance(recovery, dict) or not isinstance(recovery.get("parts"), list):
        return []
    return [
        item["output_path"] for item in recovery["parts"]
        if isinstance(item, dict) and item.get("status") == "success"
        and _absolute_path(item.get("output_path")) and _nonempty_file(item.get("output_path"))
    ]


def _segment_recovery(segment, media_path, results):
    if not results:
        return None
    for candidate in (media_path, *_segment_candidates(segment)):
        if candidate and (hit := results.get(_path_key(candidate))):
            return hit
    return None


def _classification(data, media, chat, recovery, lease_state, conflict, candidate_parts):
    if lease_state in {"busy", "unknown"}:
        return ("retry" if recovery and recovery["status"] == "retry" else "active",
                tr("Сессия занята записью или обработкой."))
    status = data.get("status")
    abandoned = status == "recording"
    if abandoned and (data.get("capture_lease") is not True or lease_state != "free"):
        return "active", tr("Журнал открыт старой версией или состояние процесса неизвестно.")
    interrupted_retry = recovery and recovery["status"] == "retry"
    if (abandoned or interrupted_retry) and any(_media_open(path) for path in candidate_parts if _nonempty_file(path)):
        return "active", tr("Не удалось подтвердить, что части записи свободны.")
    if not abandoned and status not in ("completed", "stopped", "failed", "incomplete", "cancelled", "offline"):
        return "error", tr("Неизвестное состояние журнала записи.")
    if conflict:
        return "error", tr("Видео или архив чата указаны в нескольких журналах.")
    if status == "offline" and not media:
        return "offline", tr("Эфир не шёл. Запись не началась.")
    if not media:
        combined = _verified_combined_outputs(recovery)
        if combined and status in ("completed", "stopped", "incomplete", "failed"):
            auto_deleted = any(isinstance(item, dict) and item.get("source_deleted")
                               for item in (recovery or {}).get("parts", []))
            reason = (tr("Исходное видео без чата удалено после сведения; повторная обработка недоступна.")
                      if auto_deleted else tr("Исходное видео отсутствует; доступно видео с чатом."))
            return ("completed" if status in ("completed", "stopped") else "incomplete"), reason
        return "error", tr("Части записи отсутствуют или пусты.")
    if not chat:
        if status in ("completed", "stopped"):
            return "video_only", tr("Архив чата отсутствует или пуст.")
        return "error", tr("Архив чата отсутствует или пуст.")
    if recovery and recovery["status"] == "recovered":
        return "recovered", None
    if recovery and recovery["status"] == "skipped":
        return "video_only", None
    if abandoned or interrupted_retry or status in ("failed", "incomplete") or (recovery and recovery["status"] == "error"):
        return "error", None
    return "ready", None


def _row(session_id, entry, owners):
    path, data, error = entry
    row = dict(session_id=session_id, journal_path=str(path), channel="", created_wall_time=None,
               ended_wall_time=None, output_path=None, status=None, segments=[], media_paths=[],
               chat_paths=[], recovery=None, state="error", can_retry=False, block_reason=error)
    if data is None:
        return row
    parts = _resolved_parts(data)
    media = _unique_paths(media_path for _, media_path in parts if media_path)
    chat = session_chat_paths(data)
    recovery = _read_recovery(path, session_id)
    initial = data.get("processing")
    if recovery is None and isinstance(initial, dict) and initial.get("status") in ("ready", "error") and isinstance(initial.get("parts"), list):
        recovery = initial
    state, reason = _classification(data, media, chat, recovery, _lease_state(path),
                                    _ownership_conflict(session_id, data, owners),
                                    (candidate for segment in data["segments"] for candidate in _segment_candidates(segment)))
    results = {_path_key(item["media_path"]): item for item in recovery["parts"]
               if isinstance(item, dict) and isinstance(item.get("media_path"), str)} if recovery else {}
    row.update({key: data.get(key) for key in ("channel", "created_wall_time", "ended_wall_time", "output_path", "status")})
    row.update(segments=[dict(segment, media_path=media_path, available=media_path is not None,
                              recovery=_segment_recovery(segment, media_path, results))
                         for segment, media_path in parts],
               media_paths=media, chat_paths=chat, recovery=recovery, state=state,
               can_retry=reason is None, block_reason=reason)
    return row


def list_sessions(directory=None):
    """Return detached snapshots of UUID journals, newest first."""
    entries = _catalog(_directory(directory))
    owners = _path_owners(entries)
    rows = [_row(session_id, entry, owners) for session_id, entry in entries.items()]
    return sorted(rows, key=lambda row: (row["created_wall_time"] if isinstance(row["created_wall_time"], (int, float)) else 0,
                                         row["session_id"]), reverse=True)


def get_session(session_id, directory=None):
    """Return detail for a UUID from the local catalog."""
    session_id = normalize_session_id(session_id)
    entries = _catalog(_directory(directory))
    if session_id not in entries:
        raise FileNotFoundError(tr('Журнал сессии не найден: {0}').format(session_id))
    return _row(session_id, entries[session_id], _path_owners(entries))


def _processing_outputs(session_id, media, entries, protected):
    def default_output(path):
        return os.path.splitext(path)[0] + "_with_chat.mp4"

    output_sources = {}
    catalog_media = [path for _, data, _ in entries.values() if data is not None
                     for path in session_media_paths(data)]
    for path in (*catalog_media, *media):
        output_sources.setdefault(_path_key(default_output(path)), set()).add(_path_key(path))
    outputs = {}
    used_outputs = set()
    for path in media:
        output = default_output(path)
        key = _path_key(output)
        if key in protected or len(output_sources[key]) > 1:
            stem, extension = os.path.splitext(path)
            output = f"{stem}_{session_id}_{extension.lstrip('.')}_with_chat.mp4"
            key = _path_key(output)
        if key in protected or key in used_outputs:
            raise ValueError(tr("Путь результата пересекается с другим файлом записи."))
        outputs[path] = output
        used_outputs.add(key)
    return outputs


class _SessionProcessing:
    def __init__(self, session_id, source, canonical, data, media, chat, outputs):
        self.session_id = session_id
        self.journal_path = str(source)
        self.data = data
        self.media_paths = media
        self.chat_paths = chat
        self.output_paths = outputs
        self._path = _recovery_path(canonical)
        self._record = {"schema_version": 1, "session_id": session_id,
                        "attempt_id": uuid.uuid4().hex, "started_wall_time": time.time(),
                        "ended_wall_time": None, "status": "retry", "parts": [], "error": None}
        self._finished = False
        write_session_json(self._path, self._record)

    def finish(self, status="recovered", parts=(), error=None):
        if self._finished:
            raise RuntimeError("Session processing was already finalized")
        if status not in {"recovered", "skipped", "error"}:
            raise ValueError("Invalid session processing result")
        self._record.update(status=status, parts=list(parts), error=error, ended_wall_time=time.time())
        write_session_json(self._path, self._record)
        self._finished = True


def _session_reference(reference, directory):
    catalog = _directory(directory)
    try:
        session_id = normalize_session_id(reference)
    except ValueError:
        source = Path(reference).absolute()
        data = load_session(source)
        session_id = normalize_session_id(data["session_id"])
        # A copied journal uses the same canonical ownership guard where the
        # original is known. Direct paths to alternate archives still work.
        if (directory is None and not (catalog / (session_id + ".json")).is_file()
                and (source.parent / (session_id + ".json")).is_file()):
            catalog = source.parent
    else:
        source = catalog / (session_id + ".json")
    return session_id, source, catalog


@contextmanager
def claim_session_processing(reference, directory=None):
    """Validate a UUID or legacy JSON path, then own its recovery until exit."""
    session_id, source, catalog = _session_reference(reference, directory)
    canonical = catalog / (session_id + ".json")
    lease_before = _lease_state(canonical)
    if lease_before in {"busy", "unknown"}:
        raise SessionBusyError(tr("Сессия занята записью или обработкой."))
    catalog.mkdir(parents=True, exist_ok=True)
    with open_session_lease(canonical, create=True):
        data = _load_journal(source, session_id)
        owner = _load_journal(canonical, session_id) if canonical.is_file() else data
        media = session_media_paths(data)
        chat = session_chat_paths(data)
        recovery = _read_recovery(canonical, session_id)
        entries = _catalog(catalog)
        owners = _path_owners(entries)
        state, reason = _classification(owner, media, chat, recovery, lease_before,
                                        _ownership_conflict(session_id, data, owners),
                                        (candidate for segment in owner["segments"] + data["segments"]
                                         for candidate in _segment_candidates(segment)))
        if reason:
            if state == "active":
                raise SessionBusyError(reason)
            raise ValueError(reason)
        outputs = _processing_outputs(session_id, media, entries, owners.keys() | _owned_path_keys(data))
        attempt = _SessionProcessing(session_id, source, canonical, data, media, chat, outputs)
        try:
            yield attempt
        except BaseException as exc:
            if not attempt._finished:
                try:
                    attempt.finish("error", error=str(exc) or type(exc).__name__)
                except (OSError, ValueError, TypeError):
                    pass  # Keep the original processing error.
            raise
        else:
            if not attempt._finished:
                attempt.finish("error", error=tr("Обработка завершилась без результата."))
