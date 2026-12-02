"""Translate recorder output into independent, per-session GUI state."""

from lib.i18n import tr

from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
import re
import time


ANSI = re.compile(r"\x1b\[[0-9;]*m")
FIELDS = re.compile(r"(?<![a-z_])([a-z_]+)=(\S+)", re.IGNORECASE)
CAPTURE_STAGES = {"waiting", "checking", "recording", "reconnecting", "network_error", "retrying", "stalled"}
TERMINAL_STAGES = {"cancelled", "ended", "incomplete", "error"}
FINISHING_STAGES = {"stopping", "finalizing", "rendering", "compositing"} | TERMINAL_STAGES
STATUS = {
    "waiting": (tr("Ожидание"), tr("Ожидание эфира")),
    "checking": (tr("Подключение"), tr("Проверяем доступность эфира")),
    "stalled": (tr("Нет новых данных"), tr("Проверяем эфир и подключение")),
    "retrying": (tr("Повтор"), tr("Повторное подключение к эфиру")),
    "finalizing": (tr("Сохранение"), tr("Готовим записанные части к обработке")),
    "stopping": (tr("Остановка"), tr("Завершаем подключение")),
    "rendering": (tr("Рендер чата"), tr("Готовим видео чата · этап 1 из 2")),
    "compositing": (tr("Сведение"), tr("Накладываем чат · этап 2 из 2")),
    "cancelled": (tr("Отменено"), tr("Ожидание отменено. Видео не записано.")),
    "ended": (tr("Завершено"), tr("Сессия завершена")),
    "incomplete": (tr("Частично"), tr("Запись или обработка завершилась частично. Подробности в логе.")),
    "error": (tr("Ошибка"), tr("Подробности в логе записи")),
}
CHAT_LABELS = {
    "unknown": tr("ожидаем статус"), "disabled": tr("выключен"), "connecting": tr("подключение"),
    "connected": tr("подключён"), "reconnecting": tr("переподключение"), "unavailable": tr("недоступен"),
    "stopped": tr("остановлен"),
}


def format_bytes(size):
    if not size:
        return tr("ещё нет данных")
    if size >= 2**30:
        return tr('{0} ГиБ').format(f'{size / 2 ** 30:.2f}')
    return tr('{0} МиБ').format(f'{size / 2 ** 20:.1f}')


def duration(seconds):
    hours, rest = divmod(max(0, int(seconds)), 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


@dataclass
class RecordingState:
    session_id: str
    directory: Path
    stage: str
    active: bool = True
    has_media: bool = False
    stop_requested: bool = False
    lifecycle_seen: bool = False
    reason: str = ""
    detail: str = ""
    saved_file: str = ""
    progress: float = -1.0
    recording_since: float | None = None
    last_media_at: float | None = None
    reconnect_until: float | None = None
    network_attempt: str = ""
    direct: bool = False
    started_from_wait: bool = False
    auto_started: bool = False
    stream_id: str | None = None
    recording_notified: bool = False
    processing_notified: bool = False
    video: tuple | None = None
    chat: tuple = ("unknown", 0, "unknown")
    log: deque = field(default_factory=lambda: deque(maxlen=600))

    def transition(self, stage, reason="", *, has_media=False):
        self.has_media |= has_media
        if self.stop_requested and stage in CAPTURE_STAGES:
            return
        if stage == "recording" and reason == "source_confirmed" and not self.has_media:
            stage = "checking"
        if stage == "recording":
            if self.stage != "recording":
                self.detail = ""
            if self.recording_since is None:
                self.recording_since = time.monotonic()
            self.last_media_at = time.monotonic()
        elif stage == "waiting" and not self.has_media:
            self.recording_since = None
        if stage != self.stage:
            self.progress = -1.0
            self.detail = ""
        self.stage, self.reason = stage, reason

    def consume(self, line):
        clean = ANSI.sub("", line).strip()
        if not clean:
            return
        if clean.startswith("[VIDEO_STATUS] "):
            fields = dict(FIELDS.findall(clean))
            try:
                size = int(fields["bytes"])
                age = None if fields["age"] == "unknown" else int(fields["age"])
                free = None if fields["free"] == "unknown" else int(fields["free"])
            except (KeyError, ValueError):
                return
            self.video = size, age, free, time.monotonic()
            return
        if clean.startswith("[CHAT_STATUS] "):
            fields = dict(FIELDS.findall(clean))
            try:
                state, count = fields["state"], int(fields["saved"])
            except (KeyError, ValueError):
                return
            if state in CHAT_LABELS:
                self.chat = state, count, fields.get("archive", "unknown")
            return

        lower = clean.lower()
        transient = self._transient(lower)
        if transient and self.log and self._transient(self.log[-1].lower()) == transient:
            self.log[-1] = clean
        else:
            self.log.append(clean)
        if "[lifecycle]" in lower:
            fields = dict(FIELDS.findall(clean))
            stage = fields.get("state")
            if stage in CAPTURE_STAGES | {"finalizing"} | TERMINAL_STAGES:
                self.lifecycle_seen = True
                self.transition(stage, fields.get("reason", ""), has_media=fields.get("has_media") == "1")
            return
        if clean.startswith("[TOOL_SETUP_ERROR] ") and not self.stop_requested:
            self.transition("error", "tool_setup")
            self.detail = clean.removeprefix("[TOOL_SETUP_ERROR] ")
            return
        if "[direct_fallback]" in lower:
            self.direct = True
            return
        if "финализация файла записи:" in lower or "finalizing recording file:" in lower:
            self.transition("finalizing", has_media=True)
            return
        if lower.startswith("[1/2]") and "failed" not in lower:
            self._progress("rendering", clean)
            return
        if lower.startswith("[2/2]") and "failed" not in lower:
            self._progress("compositing", clean)
            return
        if "live recording saved to " in lower:
            candidate = Path(clean[lower.index("live recording saved to ") + len("live recording saved to "):])
            self._saved(candidate)
            return
        if "successfully saved video with chat:" in lower:
            self._saved(self.directory / clean.split(":", 1)[1].strip())
            return
        if self.stage in FINISHING_STAGES:
            return
        if "[reconnect_check]" in lower:
            fields = dict(FIELDS.findall(clean))
            try:
                remaining = int(fields.get("remaining", 0))
            except ValueError:
                return
            self.reconnect_until = time.monotonic() + remaining
            self.transition("reconnecting", self.reason, has_media=True)
        elif "[network_error]" in lower:
            fields = dict(FIELDS.findall(clean))
            attempt, maximum = fields.get("attempt", "1"), fields.get("max_attempts", "0")
            self.network_attempt = f"{attempt}/{maximum}" if maximum != "0" else attempt
            self.transition("network_error", "transport_error")
        elif "[watchdog_stall]" in lower:
            self.transition("stalled", "media_stall")
        elif any(marker in lower for marker in ("remaining time until next attempt", "waiting for video",
                 "is offline", "is not currently live", "channel is not live", "stream is offline")):
            self.transition("reconnecting" if self.has_media else "waiting", "offline")
        elif transient == "download":
            self._download_progress(clean, lower)

    @staticmethod
    def _transient(lower):
        if "[download]" in lower or "frame=" in lower or ("time=" in lower and "bitrate=" in lower):
            return "download"
        if "[reconnect_check]" in lower or "remaining time until next attempt" in lower:
            return "countdown"
        if "%" in lower and lower.startswith(("[1/2]", "[2/2]")):
            return lower[:5]
        return ""

    def _download_progress(self, clean, lower):
        if self.lifecycle_seen and self.stage != "recording":
            return
        if "destination:" in lower and not self.lifecycle_seen:
            self.transition("checking", "source_confirmed")
            return
        values = (re.search(pattern, lower) for pattern in (
            r"\bframe=\s*(\d+)", r"\bsize=\s*([0-9.]+)\s*[kmgt]?i?b", r"(\d+(?:\.\d+)?)%",
            r"\bat\s+~?(\d+(?:\.\d+)?)\s*[kmgt]?i?b/s",
        ))
        if not any(match and float(match[1]) > 0 for match in values):
            return
        self.transition("recording", "downloading", has_media=True)
        speed = re.search(r"\bspeed=\s*(\d+(?:\.\d+)?x)|\bat\s+([~0-9.]+\s*[KMGT]?i?B/s)",
                          clean, re.IGNORECASE)
        self.detail = tr('Скорость · {0}').format(speed[1] or speed[2]) if speed else ""

    def _progress(self, stage, clean):
        self.transition(stage, has_media=True)
        match = re.search(r"(\d+(?:\.\d+)?)%", clean)
        if match:
            self.progress = min(100.0, float(match[1]))
        if stage == "compositing" and "|" in clean:
            _, _, elapsed = clean.partition("|")
            self.detail = " · ".join(part.strip() for part in elapsed.split("|") if part.strip())

    def _saved(self, path):
        if path.is_file():
            self.saved_file = str(path)
            self.has_media = True

    @property
    def ended_offline(self):
        return self.stage == "ended" and self.reason == "offline" and not self.has_media and not self.stop_requested

    def finish(self, returncode):
        self.active = False
        if self.ended_offline or (self.stage == "error" and self.reason == "tool_setup"):
            return
        if returncode:
            self.transition("incomplete" if self.stage == "incomplete" else "error")
            self.detail = tr('Код выхода {0}. Подробности в логе.').format(returncode)
        elif self.stage != "incomplete" and (self.stage, self.reason) != ("ended", "chat_empty"):
            cancelled = self.stage == "cancelled" or (self.stop_requested and not self.has_media)
            self.transition("cancelled" if cancelled else "ended")

    def presentation(self):
        now = time.monotonic()
        if self.stage == "reconnecting":
            remaining = f" · {duration(self.reconnect_until - now)}" if self.reconnect_until is not None else ""
            detail = tr("Эфир завершён · проверяем перезапуск") if self.reason == "offline" else tr("Проверяем перезапуск эфира")
            return tr("Реконнект") + remaining, detail
        if self.stage == "network_error":
            count = f" · {self.network_attempt}" if self.network_attempt else ""
            return tr("Сбой сети") + count, tr("Проверяем подключение к эфиру")
        if self.stage == "recording":
            elapsed = duration(now - (self.recording_since or now))
            label = tr('Запись · {0}').format(elapsed)
            if self.direct:
                label += tr(" · напрямую")
            age = self.video_age(now)
            detail = tr('Ожидание видеоданных · {0} с').format(age) if age is not None and age >= 45 else self.detail
            return label, detail or tr("Записываем эфир")
        badge, detail = STATUS.get(self.stage, STATUS["checking"])
        if self.stage == "checking" and self.reason == "media_stall":
            badge, detail = STATUS["stalled"]
        elif self.stage == "checking" and self.reason == "tool_setup":
            return tr("Подготовка"), tr("Загружаем инструменты записи · только при первой необходимости")
        elif self.stage == "checking" and self.reason in {"startup_timeout", "source_confirmed"}:
            detail = tr("Ожидаем первые видеоданные")
        elif self.stage == "incomplete" and self.reason == "chat_processing_failed":
            detail = tr("Исходное видео сохранено. Не удалось наложить чат. Подробности в логе.")
        elif self.stage == "ended":
            if self.ended_offline:
                return tr("Офлайн"), self.detail or tr("Стрим сейчас не идёт")
            if self.reason == "chat_empty":
                detail = tr("Исходное видео сохранено. За время записи не найдено сообщений для наложения.")
            else:
                detail = tr("Файлы записи сохранены") if self.has_media else tr("Эфир завершён без записи")
        return badge, self.detail or detail

    def video_age(self, now):
        if self.video:
            _, age, _, at = self.video
            return age + int(now - at) if age is not None else None
        return int(now - self.last_media_at) if self.last_media_at is not None else None

    def telemetry(self):
        video, disk = tr("ожидаем замер"), tr("ожидаем замер")
        if self.video:
            size, _, free, _ = self.video
            video = format_bytes(size)
            age = self.video_age(time.monotonic())
            if size and age is not None and self.stage in {"recording", "checking", "stalled"}:
                video += tr(" · растёт") if age <= 3 else tr(' · без роста {0} с').format(age)
            if free is not None:
                disk = tr('свободно {0} ГиБ').format(f'{free / 2 ** 30:.1f}') if free >= 2**30 else tr('свободно {0} МиБ').format(f'{free / 2 ** 20:.1f}')
            else:
                disk = tr("нет данных")
        state, count, archive = self.chat
        chat = CHAT_LABELS[state]
        if state not in {"disabled", "unknown"}:
            chat += tr(' · сохранено {0}').format(count)
        if archive == "unavailable":
            chat += tr(" · архив недоступен")
        return tr('Видео · {0}  |  Диск · {1}\nЧат · {2}').format(video, disk, chat)
