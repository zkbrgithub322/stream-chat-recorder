"""Presentation data for the recording session catalog."""

from lib.i18n import tr

from datetime import datetime
from pathlib import Path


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

def present_session(row, *, processing=False):
    state_label = _state_label("processing" if processing else row.get("state") or row.get("status"))
    candidates = [row.get("output_path")]
    for segment in row.get("segments", ()):
        candidates.extend(((segment.get("recovery") or {}).get("output_path"),
                           segment.get("media_path"), segment.get("path")))
    file = next((item for item in candidates if item and Path(item).is_file()), "")
    return {
        "session_id": row["session_id"],
        "channel": row.get("channel") or "—",
        "created": _format_time(row.get("created_wall_time")),
        "state": row.get("state") or row.get("status") or "",
        "stateLabel": state_label,
        "parts": len(row.get("segments", ())),
        "details": _format_details(row, state_label),
        "can_retry": bool(row.get("can_retry") and not processing),
        "canOpen": bool(file),
        "output_path": file,
        "block_reason": row.get("block_reason") or "",
    }
