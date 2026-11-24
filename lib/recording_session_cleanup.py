"""Plan and recycle files for finished recording sessions with exact UUID ownership."""

from lib.i18n import tr

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from . import recording_sessions as sessions
from .recording_session import SessionBusyError, normalize_session_id, open_session_lease


_FINISHED = {"completed", "stopped", "failed", "incomplete", "cancelled", "offline"}
_CHAT_SUFFIXES = ("_chat.json", "_chat.mp4", "_chat_mask.mp4")


@dataclass(frozen=True)
class CleanupFile:
    path: str
    kind: str
    size: int
    identity: tuple


@dataclass(frozen=True)
class CleanupEntry:
    session_id: str
    files: tuple[CleanupFile, ...]
    requires_existing_lease: bool = False


@dataclass(frozen=True)
class CleanupPlan:
    directory: Path
    include_files: bool
    entries: tuple[CleanupEntry, ...]
    skipped: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class CleanupResult:
    removed_sessions: tuple[str, ...]
    moved_files: tuple[str, ...]
    skipped: tuple[tuple[str, str], ...]


def _is_link(info):
    return (stat.S_ISLNK(info.st_mode)
            or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def _check_directory(path):
    if os.name == "nt" and path.drive.startswith("\\\\"):
        raise ValueError(tr('Сетевая папка не поддерживает безопасную очистку: {0}').format(path))
    for ancestor in reversed((path, *path.parents)):
        info = ancestor.lstat()
        if _is_link(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError(tr('Небезопасный путь к папке: {0}').format(ancestor))


def _file(path, kind):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    _check_directory(path.parent)
    if _is_link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(tr('Небезопасный тип файла или ссылка: {0}').format(path))
    return CleanupFile(str(path), kind, info.st_size,
                       (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns))


def _part_results(data, recovery):
    for report in (data.get("processing"), recovery):
        if isinstance(report, dict) and isinstance(report.get("parts"), list):
            yield from (result for result in report["parts"] if isinstance(result, dict))


def _path_index(entries):
    """Protect registered inputs and outputs, including aliases and empty parts."""
    owners, backups = {}, set()
    for session_id, (journal, data, _) in entries.items():
        if data is None:
            continue
        backup = data.get("backup_chat_path")
        if sessions._absolute_path(backup):
            backups.add(sessions._path_key(backup))
        paths = [data.get("output_path"), data.get("raw_chat_path"), backup]
        for segment in data["segments"]:
            paths.extend(sessions._segment_candidates(segment))
        for result in _part_results(data, sessions._read_recovery(journal, session_id)):
            paths.extend((result.get("media_path"), result.get("output_path")))
        for path in paths:
            if sessions._absolute_path(path):
                owners.setdefault(sessions._path_key(path), set()).add(session_id)
    return owners, backups


def _chat_archive_path(path):
    return any(parent.name.casefold() == "raw_chats" and parent.parent.name.casefold() == "logs"
               for parent in path.parents)


def _has_identical_backup(working, backup, archive_dir):
    """The recording folder may contain messages the permanent archive could not save."""
    if not sessions._absolute_path(backup):
        return False
    backup = Path(backup)
    if (backup != archive_dir / working.name
            or sessions._path_key(working) == sessions._path_key(backup)):
        return False
    try:
        source = _file(working, "chat")
        archive = _file(backup, "chat")
        if not source or not archive or not archive.size or source.size != archive.size:
            return False
        with working.open("rb") as left, backup.open("rb") as right:
            matches = all(block == right.read(len(block)) for block in iter(lambda: left.read(1024 * 1024), b""))
        return matches and _file(working, "chat") == source and _file(backup, "chat") == archive
    except (OSError, ValueError):
        return False


def _media_candidates(session_id, data, recovery, archive_dir):
    output = data.get("output_path")
    if not sessions._media_path(output):
        raise ValueError(tr("Журнал не содержит подтверждённого пути к записи."))
    base = Path(output)
    if not re.fullmatch(r"[a-z0-9_]+ - Live - \d{4}-\d\d-\d\d \d\d-\d\d-\d\d "
                        rf"\[{session_id}\]", base.stem, re.IGNORECASE):
        raise ValueError(tr("Имя записи не подтверждает принадлежность к этому UUID."))
    _check_directory(base.parent)
    base_pattern = re.compile(re.escape(base.stem) + r"(?:_part[1-9][0-9]*)?", re.IGNORECASE)

    def video_stem(value):
        if not sessions._media_path(value):
            raise ValueError(tr("Журнал содержит неподдерживаемый путь к записи."))
        path = Path(value)
        name = Path(path.stem) if path.suffix.casefold() == ".part" else path
        if (os.path.normcase(path.parent) != os.path.normcase(base.parent)
                or not base_pattern.fullmatch(name.stem) or ":" in path.name):
            raise ValueError(tr('Путь не принадлежит записи с этим UUID: {0}').format(path))
        # Chat processing uses splitext on the actual media path, including
        # .part inputs selected by session recovery.
        return path.stem, path.suffix.lstrip(".")

    candidates = {}
    initial = {"path": output, "aliases": []}
    for segment in (initial, *data["segments"]):
        for path in sessions._segment_candidates(segment):
            stem, _ = video_stem(path)
            candidates[Path(path)] = "recording"
            candidates[base.with_name(stem + "_with_chat.mp4")] = "combined"
            for suffix in _CHAT_SUFFIXES:
                candidates[base.with_name(stem + suffix)] = "chat"

    for result in _part_results(data, recovery):
        output = result.get("output_path")
        if not output:
            continue
        stem, extension = video_stem(result.get("media_path"))
        exact = {base.with_name(stem + "_with_chat.mp4"),
                 base.with_name(f"{stem}_{session_id}_{extension}_with_chat.mp4")}
        if not sessions._absolute_path(output) or Path(output) not in exact:
            raise ValueError(tr('Путь результата не принадлежит записи с этим UUID: {0}').format(output))
        candidates[Path(output)] = "combined"

    working = base.with_name(base.stem + "_chat.raw.jsonl")
    raw = data.get("raw_chat_path")
    if (sessions._absolute_path(raw) and Path(raw) == working
            and _has_identical_backup(working, data.get("backup_chat_path"), archive_dir)):
        candidates[working] = "chat"
    return candidates


def _validate_cleanup_state(data, include_files, existing_lease):
    status = data.get("status")
    if isinstance(status, str) and status in _FINISHED:
        return
    if status != "recording" or data.get("capture_lease") is not True or not existing_lease:
        raise SessionBusyError(tr("Сессия ещё работает или её завершение не подтверждено."))
    if include_files:
        raise ValueError(tr("Журнал записи не завершён. Эту сессию можно убрать из списка с сохранением файлов."))
    initial = {"path": data.get("output_path"), "aliases": []}
    paths = {path for segment in (initial, *data["segments"]) for path in sessions._segment_candidates(segment)}
    for path in paths:
        if _file(Path(path), "recording") and sessions._media_open(path):
            raise SessionBusyError(tr('Файл записи занят или недоступен: {0}').format(path))


def _collect(session_id, journal, data, include_files, owners, backups, *, existing_lease):
    _validate_cleanup_state(data, include_files, existing_lease)
    files = {}
    recovery = sessions._read_recovery(journal, session_id)
    if include_files:
        for path, kind in _media_candidates(session_id, data, recovery, journal.parent.parent / "raw_chats").items():
            if _chat_archive_path(path) or _chat_archive_path(path.resolve()) or sessions._path_key(path) in backups:
                continue
            file = _file(path, kind)
            if not file:
                continue
            if owners.get(sessions._path_key(path), set()) - {session_id}:
                raise ValueError(tr('Файл связан с несколькими сессиями: {0}').format(path))
            if os.name == "nt" and sessions._media_open(str(path)):
                raise SessionBusyError(tr('Файл сейчас занят или недоступен: {0}').format(path))
            files.setdefault(sessions._path_key(path), file)

    recovery_file = _file(sessions._recovery_path(journal), "recovery")
    if recovery_file:
        if recovery is None:
            raise ValueError(tr("Сведения о повторной обработке повреждены или не принадлежат сессии."))
        files[recovery_file.path] = recovery_file
    journal_file = _file(journal, "journal")
    if not journal_file:
        raise FileNotFoundError(tr("Журнал сессии больше не существует."))
    files[journal_file.path] = journal_file
    return tuple(files.values())


def _check_lock_path(journal):
    # Keep the stable lock path after cleanup so concurrent holders never guard
    # different files for the same UUID.
    _file(journal.with_suffix(".lock"), "lock")


def plan_session_cleanup(session_ids, *, include_files, directory=None, busy_ids=()):
    """Snapshot candidate paths and file identities without moving any files."""
    directory = sessions._directory(directory)
    if directory.exists():
        _check_directory(directory)
    entries = sessions._catalog(directory)
    owners, backups = _path_index(entries) if include_files else ({}, set())
    selected = entries if session_ids is None else dict.fromkeys(map(normalize_session_id, session_ids))
    busy = set(busy_ids)
    planned, skipped = [], []
    for session_id in selected:
        try:
            if session_id not in entries:
                raise FileNotFoundError(tr("Сессия больше не найдена."))
            journal, data, _ = entries[session_id]
            _check_lock_path(journal)
            lease_state = sessions._lease_state(journal)
            if session_id in busy or lease_state in {"busy", "unknown"}:
                raise SessionBusyError(tr("Сессия занята записью или обработкой."))
            if data is None:
                raise ValueError(tr("Не удалось подтвердить состояние журнала."))
            files = _collect(session_id, journal, data, include_files, owners, backups,
                             existing_lease=lease_state == "free")
        except (OSError, ValueError) as exc:
            skipped.append((session_id, str(exc)))
        else:
            planned.append(CleanupEntry(session_id, files, requires_existing_lease=data["status"] == "recording"))
    return CleanupPlan(directory, include_files, tuple(planned), tuple(skipped))


def execute_session_cleanup(plan, move_to_trash, *, busy_ids=()):
    """Recycle exactly the confirmed snapshot, keeping journals on partial failure."""
    if not plan.entries:
        return CleanupResult((), (), plan.skipped)
    _check_directory(plan.directory)
    owners, backups = _path_index(sessions._catalog(plan.directory)) if plan.include_files else ({}, set())
    busy = set(busy_ids)
    removed, moved, skipped = [], [], list(plan.skipped)
    for entry in plan.entries:
        session_id = entry.session_id
        journal = Path(entry.files[-1].path)
        try:
            if session_id in busy:
                raise SessionBusyError(tr("Сессия занята записью или обработкой."))
            _check_directory(journal.parent)
            _check_lock_path(journal)
            with open_session_lease(journal, create=not entry.requires_existing_lease):
                data = sessions._load_journal(journal, session_id)
                refreshed = _collect(session_id, journal, data, plan.include_files, owners, backups,
                                     existing_lease=entry.requires_existing_lease)
                if refreshed != entry.files:
                    raise ValueError(tr("Файлы изменились после просмотра. Сначала обновите список очистки."))
                for file in entry.files:
                    if _file(Path(file.path), file.kind) != file:
                        raise ValueError(tr('Файл изменился после просмотра: {0}').format(file.path))
                    if not move_to_trash(file.path):
                        raise OSError(tr('Не удалось переместить в корзину: {0}').format(file.path))
                    moved.append(file.path)
        except (OSError, ValueError) as exc:
            skipped.append((session_id, str(exc)))
        else:
            removed.append(session_id)
    return CleanupResult(tuple(removed), tuple(moved), tuple(skipped))
