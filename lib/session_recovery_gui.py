"""Presentation data for the recording session catalog."""

from lib.i18n import tr

from datetime import datetime
from pathlib import Path
import re


_STATE_LABELS = {
    "active": tr("Активна"),
    "recording": tr("Запись"),
    "ready": tr("Готова к обработке"),
    "retry": tr("Доступна повторная обработка"),
    "processing": tr("Обработка"),
    "recovered": tr("Обработана повторно"),
    "completed": tr("Завершена"),
    "stopped": tr("Остановлена"),
    "cancelled": tr("Отменена"),
    "interrupted": tr("Прервана"),
    "incomplete": tr("Сохранена частично"),
    "video_only": tr("Видео без чата"),
    "failed": tr("Ошибка"),
    "error": tr("Ошибка"),
    "success": tr("Готово"),
    "no_chat": tr("В архиве нет сообщений чата"),
    "no_comments": tr("В интервал части не попало сообщений чата"),
    "missing": tr("Файл недоступен"),
    "unknown": tr("Состояние неизвестно"),
    "offline": tr("Канал офлайн"),
    "network_error": tr("Сбой сети"),
    "media_stall": tr("Видео перестало поступать"),
    "startup_timeout": tr("Видео не поступило после подключения"),
    "session_failed": tr("Сессия завершилась с ошибкой"),
    "session_incomplete": tr("Сессия сохранена частично"),
    "session_stopped": tr("Сессия остановлена"),
}


def _state_label(state):
    return _STATE_LABELS.get(state, state) if isinstance(state, str) and state else "—"


def _format_time(timestamp):
    try:
        return datetime.fromtimestamp(timestamp).strftime("%d.%m.%Y %H:%M:%S")
    except (TypeError, ValueError, OverflowError, OSError):
        return "—"


def _format_details(row, state_label):
    lines = [f"UUID  {row['session_id']}",
             tr('Начало  {0}').format(_format_time(row.get('created_wall_time'))),
             tr('Состояние  {0}').format(state_label)]
    if row.get("ended_wall_time") is not None:
        lines.append(tr('Окончание  {0}').format(_format_time(row['ended_wall_time'])))
    if row.get("output_path"):
        lines.append(tr('Файл записи  {0}').format(row['output_path']))
    if row.get("chat_paths"):
        lines.append(tr("Архив чата доступен"))
    recovery = row.get("recovery") or {}
    error = recovery.get("error") or row.get("error")
    if error:
        lines.extend(("", tr("Ошибка"), str(error)))
    if row.get("block_reason") and row["block_reason"] != error:
        lines.extend(("", str(row["block_reason"])))
    lines.extend(("", tr("Части записи")))
    for index, segment in enumerate(row.get("segments", ()), 1):
        attempt = segment.get("recovery") or {}
        status = _state_label(segment.get("status"))
        if segment.get("available") is False:
            status += (tr(" · исходник удалён после сведения")
                       if attempt.get("source_deleted") else tr(" · файл недоступен"))
        lines.append(f"{index}. {segment.get('media_path') or segment.get('path') or '—'}")
        result = segment.get("returncode")
        if result not in (None, 0):
            status += tr(' · код выхода {0}').format(result)
        reason = segment.get("end_reason")
        if reason and reason != segment.get("status"):
            status += f" · {_state_label(reason)}"
        lines.append(f"    {status}")
        if attempt.get("status"):
            lines.append(tr('    Обработка  {0}').format(_state_label(attempt['status'])))
        if attempt.get("output_path"):
            lines.append(tr('    Результат  {0}').format(attempt['output_path']))
        if attempt.get("error"):
            lines.append(tr('    Ошибка обработки  {0}').format(attempt['error']))
    if not row.get("segments"):
        lines.append(tr("Журнал пока не содержит частей."))
    return "\n".join(lines)

def present_session(row, *, processing=False, recovery_progress=None):
    """Build a GUI-ready session row dictionary with optional live recovery state."""
    if recovery_progress is not None:
        processing = True
    state_label = (
        recovery_progress.get("stageLabel") or _state_label("processing")
        if recovery_progress
        else _state_label("processing" if processing else row.get("state") or row.get("status"))
    )
    candidates = [row.get("output_path")]
    for segment in row.get("segments", ()):
        candidates.extend(((segment.get("recovery") or {}).get("output_path"),
                           segment.get("media_path"), segment.get("path")))
    file = next((item for item in candidates if item and Path(item).is_file()), "")
    if recovery_progress:
        progress = recovery_progress.get("progress", -1.0)
        try:
            progress_val = float(progress)
        except (TypeError, ValueError):
            progress_val = -1.0
        stage = recovery_progress.get("stage") or "preparing"
        stage_detail = recovery_progress.get("stageDetail") or tr("Идёт повторная обработка сессии")
        part_label = recovery_progress.get("partLabel") or ""
        part_index = int(recovery_progress.get("partIndex") or 0)
        part_total = int(recovery_progress.get("partTotal") or 0)
        progress_text = recovery_progress.get("progressText") or (f"{progress_val:.1f}%" if progress_val >= 0 else "")
        indeterminate = bool(recovery_progress.get("indeterminate", progress_val < 0))
    elif processing:
        stage = "preparing"
        stage_detail = tr("Идёт повторная обработка сессии")
        part_label = ""
        part_index = 0
        part_total = 0
        progress_val = -1.0
        progress_text = ""
        indeterminate = True
    else:
        stage = ""
        stage_detail = ""
        part_label = ""
        part_index = 0
        part_total = 0
        progress_val = -1.0
        progress_text = ""
        indeterminate = False
    return {
        "session_id": row["session_id"],
        "channel": row.get("channel") or "—",
        "created": _format_time(row.get("created_wall_time")),
        "state": "processing" if processing else (row.get("state") or row.get("status") or ""),
        "stateLabel": state_label,
        "stage": stage,
        "stageDetail": stage_detail,
        "partLabel": part_label,
        "partIndex": part_index,
        "partTotal": part_total,
        "progress": progress_val,
        "progressText": progress_text,
        "indeterminate": indeterminate,
        "parts": len(row.get("segments", ())),
        "details": _format_details(row, state_label),
        "can_retry": bool(row.get("can_retry") and not processing),
        "canOpen": bool(file),
        "output_path": file,
        "block_reason": row.get("block_reason") or "",
    }


def apply_recovery_progress(row, recovery_progress=None):
    """Overlay live recovery progress onto an existing presented session row."""
    updated = dict(row)
    snap = recovery_progress or {}
    state_label = snap.get("stageLabel") or _state_label("processing")
    progress = snap.get("progress", -1.0)
    try:
        progress_val = float(progress)
    except (TypeError, ValueError):
        progress_val = -1.0
    updated.update({
        "state": "processing",
        "stateLabel": state_label,
        "stage": snap.get("stage") or "preparing",
        "stageDetail": snap.get("stageDetail") or tr("Идёт повторная обработка сессии"),
        "partLabel": snap.get("partLabel") or "",
        "partIndex": int(snap.get("partIndex") or 0),
        "partTotal": int(snap.get("partTotal") or 0),
        "progress": progress_val,
        "progressText": snap.get("progressText") or (f"{progress_val:.1f}%" if progress_val >= 0 else ""),
        "indeterminate": bool(snap.get("indeterminate", progress_val < 0)),
        "can_retry": False,
        "block_reason": tr("Сессия занята обработкой."),
    })
    details = updated.get("details")
    if isinstance(details, str) and details:
        status_prefix = tr("Состояние  {0}").format("")
        status_line = tr("Состояние  {0}").format(state_label)
        updated["details"] = re.sub(
            rf"^{re.escape(status_prefix)}.*$",
            status_line,
            details,
            count=1,
            flags=re.MULTILINE,
        )
    return updated
