"""Qt Quick launcher for recording, monitoring and recovering streams."""

import codecs
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from operator import attrgetter
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import threading
from time import monotonic, perf_counter
import uuid

from PySide6.QtCore import QAbstractListModel, QFile, QModelIndex, QObject, Property, QSize, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QIcon, QTextCursor
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickTextDocument
from PySide6.QtQuickControls2 import QQuickStyle
from PySide6.QtWidgets import QApplication, QFileDialog

from lib.app_version import DISPLAY_VERSION
from lib.app_paths import (
    ALL_MANAGED_TOOLS, APP_NAME, CHAT_RENDERING_TOOLS, RECORDING_TOOLS, TOOL_DOWNLOADS_ENV,
    automatic_tools_enabled, config_path, data_dir, default_recording_directory, find_external_tool,
    launcher_executable, resource_path,
)
from lib.i18n import install_qml_translation, tr, ui_language
from lib import recording_sessions, twitch_user_service as channels, windows_startup
from lib.chat_position_gui import (
    PRIORITY_LABELS,
    apply_default_priority_to_all, get_default_priority, set_default_priority,
    load_all_chat_positions, set_streamer_chat_enabled, streamer_chat_preference,
    toggle_streamer_chat_enabled,
)
from lib.launcher_recording import ANSI, CAPTURE_STAGES, RecordingState, RecoveryState
from lib.live_alerts import LiveAlertTracker
from lib.qt_window_fit import WorkAreaFit
from lib.recording_quality import DEFAULT_RECORDING_QUALITY, RECORDING_QUALITIES
from lib.recording_session_cleanup import execute_session_cleanup, plan_session_cleanup
from lib.release_notes import parse_release_notes
from lib.session_recovery_gui import apply_recovery_progress, present_session
from lib.tool_setup import ensure_tools
from lib.windows_gui_instance import WindowsGuiInstance
from lib.windows_tray import WindowsTray, set_windows_app_identity
from stream_chat_recorder_gui import _write_settings_json, get_changelog_path, load_changelog_text, load_gui_settings, save_gui_settings


NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
LOGIN = re.compile(r"[a-z0-9_]{1,25}")
DEFAULT_WINDOW_WIDTH = 762
DEFAULT_WINDOW_HEIGHT = 730
MIN_WINDOW_WIDTH = 440
MIN_WINDOW_HEIGHT = 300
PREFERENCE_KEYS = (
    "record_chat", "direct_recording", "live_notifications", "process_notifications",
    "live_sound", "hide_to_tray", "pin_streamers",
    "delete_source_after_chat", "cleanup_recording_artifacts",
)


def get_default_directory():
    return str(default_recording_directory())

def _move_session_file_to_trash(path):
    file = QFile(Path(path).as_posix())
    if not file.moveToTrash():
        raise OSError(tr('Не удалось переместить в корзину: {0}. {1}').format(Path(path).name, file.errorString()))
    if os.path.lexists(path):
        raise OSError(tr('Файл остался на месте: {0}.').format(Path(path).name))
    return True


def _coerce_window_dimension(value, minimum, fallback):
    if isinstance(value, bool):
        return fallback
    try:
        parsed = int(round(float(value)))
    except (TypeError, ValueError, OverflowError):
        return fallback
    return max(minimum, parsed) if parsed <= 16777215 else fallback


class ChannelModel(QAbstractListModel):
    Entry = Qt.ItemDataRole.UserRole + 1

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows = []

    def roleNames(self):
        return {self.Entry: b"entry"}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._rows)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if index.isValid() and 0 <= index.row() < len(self._rows) and role == self.Entry:
            return self._rows[index.row()]
        return None

    def update(self, rows):
        wanted = {row["login"] for row in rows}
        for index in range(len(self._rows) - 1, -1, -1):
            if self._rows[index]["login"] not in wanted:
                self.beginRemoveRows(QModelIndex(), index, index)
                self._rows.pop(index)
                self.endRemoveRows()
        for index, row in enumerate(rows):
            previous = next((i for i in range(index, len(self._rows))
                             if self._rows[i]["login"] == row["login"]), None)
            if previous is None:
                self.beginInsertRows(QModelIndex(), index, index)
                self._rows.insert(index, row)
                self.endInsertRows()
                continue
            if previous != index:
                self.beginMoveRows(QModelIndex(), previous, previous, QModelIndex(), index)
                self._rows.insert(index, self._rows.pop(previous))
                self.endMoveRows()
            if self._rows[index] != row:
                self._rows[index] = row
                item = self.index(index, 0)
                self.dataChanged.emit(item, item, [self.Entry])


def _pipe_batches(pipe):
    """Read CR and LF progress with incremental UTF-8 decoding."""
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    tail = ""
    while chunk := pipe.read1(16384):
        lines = re.split(r"[\r\n]", tail + decoder.decode(chunk))
        tail = lines.pop()
        if tail:
            tail = tail[-65536:]
        if batch := [line for line in lines if line]:
            yield batch
    if line := tail + decoder.decode(b"", final=True):
        yield [line]


_RECORDED_TIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%d.%m.%Y %H:%M:%S",
    "%d.%m.%Y %H:%M",
)


def _parse_recorded_timestamp(value):
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in _RECORDED_TIME_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _format_last_recorded(value, *, now=None):
    """Format stored last-recorded timestamp with relative Russian day labels."""
    text = str(value or "").strip()
    if not text:
        return ""
    recorded = _parse_recorded_timestamp(text)
    if recorded is None:
        return text
    today = (now or datetime.now()).date()
    delta = (today - recorded.date()).days
    hm = recorded.strftime("%H:%M")
    if delta == 0:
        day = tr("сегодня")
    elif delta == 1:
        day = tr("вчера")
    elif delta == 2:
        day = tr("позавчера")
    else:
        day = recorded.strftime("%d.%m.%Y")
    return tr('Последняя запись · {0} в {1}').format(day, hm)


def _plan_log_sync(old_lines, new_lines):
    """Decide whether log document can be patched incrementally or needs full reset."""
    if not old_lines or not new_lines:
        return "reset", 0
    old_prefix_len = len(old_lines) - 1
    if len(new_lines) >= len(old_lines) and old_lines[:old_prefix_len] == new_lines[:old_prefix_len]:
        return "patch", 0
    for drop in range(1, len(old_lines)):
        kept_prefix_len = len(old_lines) - drop - 1
        if kept_prefix_len <= 0:
            break
        if len(new_lines) > kept_prefix_len and old_lines[drop:drop + kept_prefix_len] == new_lines[:kept_prefix_len]:
            return "patch", drop
    return "reset", 0


def _apply_log_patch(doc, old_lines, new_lines, drop):
    """Apply incremental top drops, tail replacement, and appends via QTextCursor."""
    cursor = QTextCursor(doc)
    cursor.beginEditBlock()
    try:
        if drop > 0:
            cursor.movePosition(QTextCursor.MoveOperation.Start)
            cursor.movePosition(QTextCursor.MoveOperation.NextBlock, QTextCursor.MoveMode.KeepAnchor, drop)
            cursor.removeSelectedText()
        tail_idx = len(old_lines) - drop - 1
        if tail_idx < len(new_lines) and old_lines[-1] != new_lines[tail_idx]:
            cursor.movePosition(QTextCursor.MoveOperation.End)
            cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock, QTextCursor.MoveMode.KeepAnchor)
            cursor.insertText(new_lines[tail_idx])
        if len(new_lines) > tail_idx + 1:
            cursor.movePosition(QTextCursor.MoveOperation.End)
            cursor.insertText("\n" + "\n".join(new_lines[tail_idx + 1:]))
    finally:
        cursor.endEditBlock()


class Launcher(QObject):
    settingsChanged = Signal()
    downloadDirectoryChanged = Signal()
    summaryChanged = Signal()
    hasAlinaDedicationChanged = Signal()
    refreshingChanged = Signal()
    sessionsChanged = Signal()
    sessionsBusyChanged = Signal()
    activeRecoveriesChanged = Signal()
    sessionCleanupPreviewChanged = Signal()
    sessionCleanupBusyChanged = Signal()
    logChanged = Signal()
    logAboutToSync = Signal(int)
    logSynced = Signal()
    noticeChanged = Signal()
    priorityFeedback = Signal(str, bool, arguments=["message", "failed"])
    shouldOfferPinningChanged = Signal()
    showWindow = Signal()
    hideWindow = Signal()
    allowClose = Signal()
    confirmExitRequested = Signal(str)
    toolSetupChanged = Signal()
    toolSetupRequested = Signal()

    version = Property(str, attrgetter("_version"), constant=True)
    channels = Property(QObject, attrgetter("model"), constant=True)
    hasAlinaDedication = Property(bool, lambda self: "alinadef" in self._history, notify=hasAlinaDedicationChanged)
    shouldOfferPinning = Property(bool, lambda self: (
        len(self._history) > 15
        and not bool(self._settings.get("pin_streamers"))
        and not bool(self._settings.get("pin_prompt_dismissed"))
    ), notify=shouldOfferPinningChanged)
    settings = Property("QVariantMap", attrgetter("_settings"), notify=settingsChanged)
    downloadDirectory = Property(str, attrgetter("_download"), notify=downloadDirectoryChanged)
    summary = Property(str, attrgetter("_summary"), notify=summaryChanged)
    refreshing = Property(bool, attrgetter("_refreshing"), notify=refreshingChanged)
    sessions = Property("QVariantList", attrgetter("_session_rows"), notify=sessionsChanged)
    sessionsBusy = Property(bool, attrgetter("_sessions_busy"), notify=sessionsBusyChanged)
    activeRecoveries = Property("QVariantList", attrgetter("_active_recoveries"), notify=activeRecoveriesChanged)
    sessionCleanupPreview = Property("QVariantMap", attrgetter("_session_cleanup_preview"), notify=sessionCleanupPreviewChanged)
    sessionCleanupBusy = Property(bool, attrgetter("_session_cleanup_busy"), notify=sessionCleanupBusyChanged)
    logText = Property(str, attrgetter("_log_text"), notify=logChanged)
    logTitle = Property(str, attrgetter("_log_title"), notify=logChanged)
    releaseNotes = Property("QVariantList", attrgetter("_release_notes"), constant=True)
    notice = Property(str, attrgetter("_notice"), notify=noticeChanged)
    toolSetup = Property("QVariantMap", attrgetter("_tool_setup"), notify=toolSetupChanged)
    windowWidth = Property(int, attrgetter("_window_width"), constant=True)
    windowHeight = Property(int, attrgetter("_window_height"), constant=True)
    minimumWindowWidth = Property(int, lambda self: MIN_WINDOW_WIDTH, constant=True)
    minimumWindowHeight = Property(int, lambda self: MIN_WINDOW_HEIGHT, constant=True)

    uiLanguage = Property(str, lambda self: ui_language(), constant=True)

    _version = DISPLAY_VERSION

    def __init__(self, directory, instance=None, *, auto_refresh=True):
        super().__init__()
        self.directory = directory
        self.instance = instance
        self.model = ChannelModel(self)
        self._events = queue.SimpleQueue()
        self._pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="StreamChatRecorder")
        self._tray_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="StreamChatRecorderTrayControl")
        self._tray = WindowsTray(str(self._resource("assets/icon.png")), self._post,
                                 self._restore_window, self._ask_exit)
        self._tray_pending = False
        self._tray_exit_on_failure = False
        self._closing = False
        loaded_settings = load_gui_settings()
        self._tool_setup = {
            "state": "checking" if automatic_tools_enabled() else "unavailable",
            "tools": [], "current": "", "phase": "", "received": 0, "total": 0,
            "error": "", "cancelling": False,
        }
        self._tools_ready = set()
        self._tool_scan_pending = False
        self._tool_startup_checked = False
        self._tool_prompt_dismissed = bool(loaded_settings.get("tool_setup_prompt_dismissed"))
        self._tool_setup_stop = threading.Event()
        self._settings = {
            key: bool(loaded_settings.get(key, True if key == "process_notifications" else False))
            for key in PREFERENCE_KEYS
        }
        quality = loaded_settings.get("recording_quality")
        self._settings["recording_quality"] = quality if quality in RECORDING_QUALITIES else DEFAULT_RECORDING_QUALITY
        self._settings["default_priority"] = get_default_priority()
        self._settings["pin_prompt_dismissed"] = bool(loaded_settings.get("pin_prompt_dismissed"))
        try:
            self._settings["autostart"] = windows_startup.is_autostart_enabled()
        except OSError:
            self._settings["autostart"] = False
        self._settings["autostart_available"] = sys.platform == "win32"
        self._window_width = _coerce_window_dimension(loaded_settings.get("window_width"), MIN_WINDOW_WIDTH, DEFAULT_WINDOW_WIDTH)
        self._window_height = _coerce_window_dimension(loaded_settings.get("window_height"), MIN_WINDOW_HEIGHT, DEFAULT_WINDOW_HEIGHT)
        self._window_fit = None
        self._download = get_default_directory()
        self._history = {}
        self._info = {}
        self._avatars = {}
        self._records = {}
        self._record_jobs = {}
        self._recovery_jobs = {}
        self._active_recoveries = []
        self._alerts = LiveAlertTracker()
        self._auto_record_suppressed = {}
        self._auto_record_missing_tools_notified = False
        self._refreshing = False
        self._refresh_again = False
        self._status_refresh_error = ""
        self._session_rows = []
        self._sessions_busy = False
        self._sessions_visible = False
        self._sessions_dirty = False
        self._recoveries_dirty = False
        self._session_cleanup_preview = {}
        self._session_cleanup_busy = False
        self._session_cleanup_token = ""
        self._session_cleanup_plan = None
        self._log_login = ""
        self._log_cleared_at = ""
        self._log_quick_doc = None
        self._log_synced_login = ""
        self._log_synced_lines = []
        self._notice = ""
        self._channels_dirty = False
        self._log_dirty = False
        self._summary = ""
        self._release_notes = parse_release_notes(load_changelog_text(), self._version)
        self._chat_positions = load_all_chat_positions()
        self._history_changed()

        self._event_timer = self._timer(40, self._drain)
        self._status_timer = self._timer(1000, self._refresh_chat_profiles)
        self._session_timer = self._timer(4000, self._scan_if_visible)
        if auto_refresh:
            self._refresh_timer = self._timer(60000, self.refresh)
            QTimer.singleShot(0, self.refresh)

    def _resource(self, path):
        return resource_path(path)

    def _timer(self, interval, callback):
        timer = QTimer(self)
        timer.timeout.connect(callback)
        timer.start(interval)
        return timer

    def _post(self, callback, *args):
        self._events.put((callback, args))

    def _drain(self):
        if self.instance is not None and self.instance.take_activation():
            self._restore_window()
        # Give Qt time to draw between bursts of recorder output.
        deadline = perf_counter() + 0.006
        for _ in range(128):
            try:
                callback, args = self._events.get_nowait()
            except queue.Empty:
                break
            callback(*args)
            if perf_counter() >= deadline:
                break
        if self._channels_dirty:
            self._channels_dirty = False
            self._publish_channels()
        if self._sessions_dirty:
            self._sessions_dirty = False
            self._sync_session_rows()
        if self._recoveries_dirty:
            self._recoveries_dirty = False
            self._publish_recoveries()
        if self._log_dirty:
            self._log_dirty = False
            self._emit_log_changed()
        self._check_exit()

    def _visible_log_lines(self):
        state = self._records.get(self._log_login)
        if state is None:
            return []
        lines = list(state.log)
        if self._log_cleared_at:
            try:
                lines = lines[lines.index(self._log_cleared_at) + 1:]
            except ValueError:
                pass
        return lines

    def _sync_log_document(self):
        quick_doc = self._log_quick_doc
        if quick_doc is None:
            return
        try:
            doc = quick_doc.textDocument()
        except RuntimeError:
            self._log_quick_doc = None
            return
        if doc is None:
            return
        lines = self._visible_log_lines()
        if self._log_synced_login == self._log_login and lines == self._log_synced_lines:
            return
        if self._log_synced_login != self._log_login:
            mode, drop = "reset", 0
        else:
            mode, drop = _plan_log_sync(self._log_synced_lines, lines)
        first_kept_position = doc.findBlockByNumber(drop).position() if drop else 0
        self.logAboutToSync.emit(first_kept_position)
        if mode == "reset":
            doc.setPlainText("\n".join(lines))
        else:
            _apply_log_patch(doc, self._log_synced_lines, lines, drop)
        self._log_synced_login = self._log_login
        self._log_synced_lines = list(lines)
        self.logSynced.emit()

    def _emit_log_changed(self):
        self._sync_log_document()
        self.logChanged.emit()

    @Slot(QObject)
    def bindLogDocument(self, quick_doc):
        """Render the buffered log only while LogDialog is open."""
        self._log_quick_doc = quick_doc
        doc = quick_doc.textDocument() if quick_doc is not None else None
        if doc is not None:
            doc.setUndoRedoEnabled(False)
        self._log_synced_login = ""
        self._log_synced_lines = []
        self._sync_log_document()

    @property
    def _log_text(self):
        return "\n".join(self._visible_log_lines())

    @property
    def _log_title(self):
        state = self._records.get(self._log_login)
        return f"{self._log_login} · {state.presentation()[0]}" if state else self._log_login

    def _notify(self, message):
        if self._notice:
            self._notice = ""
            self.noticeChanged.emit()
        self._notice = message
        self.noticeChanged.emit()

    def _history_changed(self):
        had_dedication = self.hasAlinaDedication
        had_offer = self.shouldOfferPinning
        self._history = {row["login"].lower(): row for row in channels.load_streamer_history()
                         if LOGIN.fullmatch(row["login"].lower())}
        self._info = {login: value for login, value in self._info.items() if login in self._history}
        self._alerts.set_channels(self._history)
        self._publish_channels()
        if had_dedication != self.hasAlinaDedication:
            self.hasAlinaDedicationChanged.emit()
        if had_offer != self.shouldOfferPinning:
            self.shouldOfferPinningChanged.emit()

    def _folder(self, login):
        custom = self._history.get(login, {}).get("download_dir")
        return str(custom) if custom and os.path.isdir(custom) else self._download

    def _refresh_chat_profiles(self):
        self._chat_positions = load_all_chat_positions()
        self._publish_channels()

    def _publish_channels(self):
        rows = []
        live = known = 0
        for login, saved in self._history.items():
            info = self._info.get(login, {})
            state = self._records.get(login)
            online = info.get("is_live") is True
            offline = info.get("is_live") is False
            known += online or offline
            live += online
            display_state = None if online and state and state.ended_offline and not state.active else state
            folder = saved.get("download_dir") or ""
            avatar = self._avatars.get(login)
            if avatar is None:
                cached = Path(channels.get_cached_avatar_path(login))
                avatar = QUrl.fromLocalFile(str(cached)).toString() if cached.is_file() else ""
                self._avatars[login] = avatar
            recovery = None if (state and state.active) else self._recovery_for_channel(login)
            if recovery is not None:
                snap = recovery.snapshot()
                card_stage = snap["stage"]
                badge = snap["stageLabel"]
                detail = tr("Повторная обработка · {0}").format(snap["stageDetail"])
                card_progress = snap["progress"]
                card_progress_text = snap["progressText"]
                recovering = True
                recovery_indeterminate = snap["indeterminate"]
                recovery_session_id = snap["session_id"]
            else:
                card_stage = display_state.stage if display_state else "idle"
                badge, detail = display_state.presentation() if display_state else (
                    tr("В эфире") if online else tr("Офлайн") if offline else tr("Статус неизвестен"),
                    _format_last_recorded(saved.get("last_recorded") or ""),
                )
                card_progress = state.progress if state and state.active else -1.0
                card_progress_text = f"{round(card_progress, 1):.1f}%" if card_progress >= 0 else ""
                recovering = False
                recovery_indeterminate = False
                recovery_session_id = ""
            record_chat = streamer_chat_preference(self._chat_positions, login)
            rows.append({
                "login": login,
                "displayName": info.get("display_name") or saved.get("display_name") or login,
                "avatarUrl": avatar,
                "isLive": online,
                "isOffline": offline,
                "viewers": info.get("viewers") or 0,
                "title": info.get("title") or "",
                "game": info.get("game") or "",
                "folder": folder,
                "stage": card_stage,
                "badge": badge,
                "detail": detail,
                "telemetry": state.telemetry() if state and state.active else "",
                "progress": card_progress,
                "progressText": card_progress_text,
                "active": bool(state and state.active),
                "recovering": recovering,
                "recoveryIndeterminate": recovery_indeterminate,
                "recoverySessionId": recovery_session_id,
                "hasMedia": bool(state and state.has_media),
                "savedFile": state.saved_file if state else "",
                "hasLog": bool(state),
                "canStop": bool(state and state.active and state.stage in CAPTURE_STAGES),
                "pinned": bool(saved.get("pinned", False)),
                "autoRecord": bool(saved.get("auto_record", False)),
                "recordChat": record_chat,
            })
        pin_enabled = bool(self._settings.get("pin_streamers"))
        rows.sort(key=lambda row: (0 if (pin_enabled and row["pinned"]) else 1,
                                   0 if (row["active"] or row["recovering"]) else 1 if row["isLive"] else 2,
                                   -row["viewers"] if not (row["active"] or row["recovering"]) and row["isLive"] else 0))
        self.model.update(rows)
        summary = ""
        if self._history:
            if self._refreshing:
                summary = tr("Проверяем статусы")
            elif self._status_refresh_error:
                summary = tr("Не удалось обновить статусы")
            elif known:
                summary = tr('В эфире {0} из {1}').format(live, len(self._history))
            else:
                summary = tr("Статус неизвестен")
        if summary != self._summary:
            self._summary = summary
            self.summaryChanged.emit()

    @Slot(str)
    def addChannel(self, text):
        if self._closing:
            return
        login = self._normalize_channel(text)
        if not login:
            self._notify(tr("Введите имя стримера или ссылку на его канал Twitch."))
            return
        try:
            if channels.add_or_bump_streamer(login):
                self._history_changed()
                if self._refreshing:
                    self._refresh_again = True
                else:
                    self.refresh()
        except OSError as error:
            self._notify(tr('Не удалось сохранить стримера. {0}').format(error))

    @staticmethod
    def _normalize_channel(text):
        text = text.strip().lower()
        match = re.fullmatch(r"(?:https?://)?(?:www\.|m\.)?twitch\.tv/([a-z0-9_]{1,25})/?(?:[?#].*)?", text)
        if match:
            return match[1]
        text = text.lstrip("@#")
        return text if LOGIN.fullmatch(text) else ""

    @Slot(str)
    def removeChannel(self, login):
        if login not in self._history or login in self._record_jobs:
            return
        try:
            channels.remove_streamer(login)
        except OSError as error:
            self._notify(tr('Не удалось удалить стримера. {0}').format(error))
            return
        self._records.pop(login, None)
        self._history_changed()

    @Slot()
    def refresh(self):
        if self._refreshing or not self._history or self._closing:
            return
        self._refreshing = True
        self.refreshingChanged.emit()
        self._publish_channels()
        self._pool.submit(self._fetch_channels, tuple(self._history))

    def _fetch_channels(self, logins):
        info, avatars, error = {}, {}, ""
        try:
            info = channels.fetch_twitch_streamers_info(logins)
            for login, data in info.items():
                if data.get("avatar_url"):
                    channels.load_avatar_image(login, data["avatar_url"])
                    path = Path(channels.get_cached_avatar_path(login))
                    if path.is_file():
                        avatars[login] = QUrl.fromLocalFile(str(path)).toString()
        except Exception as exc:
            error = str(exc)
        finally:
            self._post(self._apply_refresh, info, avatars, error)

    def _display_name(self, login):
        info = self._info.get(login) or {}
        saved = self._history.get(login) or {}
        return info.get("display_name") or saved.get("display_name") or login

    def _apply_refresh(self, info, avatars, error):
        self._refreshing = False
        self.refreshingChanged.emit()
        accepted = {login: value for login, value in info.items() if login in self._history}
        self._info.update(accepted)
        self._avatars.update(avatars)
        for login, data in accepted.items():
            if data.get("is_live") is False:
                self._auto_record_suppressed.pop(login, None)
            elif data.get("is_live") is True:
                sup = self._auto_record_suppressed.get(login)
                sid = data.get("stream_id")
                if sup and sup.get("stream_id") and sid and sid != sup["stream_id"]:
                    self._auto_record_suppressed.pop(login, None)
        alerts = self._alerts.observe(accepted)
        if error and error != self._status_refresh_error and not self._closing:
            self._notify(tr('Не удалось обновить статусы. {0}').format(error))
        self._status_refresh_error = error or (tr("Статус неизвестен") if not accepted else "")
        if alerts and not self._closing:
            names = [item.get("display_name") or item["login"] for item in alerts]
            if len(names) == 1:
                self._send_notification(tr('{0} в эфире').format(names[0]), alerts[0].get("title") or tr("Стрим начался"))
            else:
                suffix = tr(' и ещё {0}').format(len(names) - 4) if len(names) > 4 else ""
                self._send_notification(tr("Начались новые эфиры"), ", ".join(names[:4]) + suffix)
        self._publish_channels()
        if not self._closing:
            self._check_auto_record()
        if self._refresh_again:
            self._refresh_again = False
            self.refresh()

    def _check_auto_record(self):
        if self._closing:
            return
        now = monotonic()
        for login, saved in tuple(self._history.items()):
            if not saved.get("auto_record") or login in self._record_jobs:
                continue
            info = self._info.get(login) or {}
            if info.get("is_live") is not True:
                continue
            sup = self._auto_record_suppressed.get(login)
            if sup:
                sid = info.get("stream_id")
                if sup.get("until") == float("inf"):
                    continue
                if sup.get("stream_id") and sid and sup["stream_id"] == sid:
                    continue
                if now < sup.get("until", 0.0):
                    continue
                self._auto_record_suppressed.pop(login, None)
            self._start_recording(login, False, auto_started=True)

    def _update_tool_setup(self, *, busy_tools=(), **changes):
        self._tool_setup = {
            **self._tool_setup,
            **changes,
            "tools": [
                {"name": name, "state": "ready" if name in self._tools_ready else
                 "working" if name in busy_tools else "missing"}
                for name in ALL_MANAGED_TOOLS
            ],
        }
        self.toolSetupChanged.emit()

    @staticmethod
    def _detect_tools():
        ready = set()
        for name in ALL_MANAGED_TOOLS:
            try:
                if find_external_tool(name):
                    ready.add(name)
            except (OSError, RuntimeError):
                pass
        return ready

    def _scan_tool_setup(self, *, offer=False):
        if self._closing or self._tool_scan_pending or self._tool_setup["state"] in {"unavailable", "working"}:
            return
        self._tool_scan_pending = True
        self._update_tool_setup(state="checking", current="", phase="", received=0, total=0, error="")

        def run():
            self._post(self._finish_tool_scan, self._detect_tools(), offer)

        self._pool.submit(run)

    def _finish_tool_scan(self, ready, offer):
        self._tool_scan_pending = False
        if self._closing:
            return
        self._tools_ready = ready
        missing = len(ready) < len(ALL_MANAGED_TOOLS)
        self._update_tool_setup(state="missing" if missing else "ready")
        if offer and missing and not self._tool_prompt_dismissed:
            self.toolSetupRequested.emit()

    @Slot()
    def checkToolSetup(self):
        if self._tool_startup_checked:
            return
        self._tool_startup_checked = True
        self._scan_tool_setup(offer=True)

    @Slot()
    def openToolSetup(self):
        if self._closing or self._tool_setup["state"] == "unavailable":
            return
        self._scan_tool_setup()
        self.toolSetupRequested.emit()

    @Slot()
    def dismissToolSetup(self):
        if self._tool_setup["state"] not in {"missing", "error", "cancelled"} or self._tool_prompt_dismissed:
            return
        self._tool_prompt_dismissed = True
        try:
            save_gui_settings({"tool_setup_prompt_dismissed": True})
        except (OSError, ValueError) as error:
            self._notify(tr('Не удалось сохранить настройки. {0}').format(error))

    @Slot()
    def beginToolSetup(self):
        if self._closing or self._tool_setup["state"] not in {"missing", "error", "cancelled"}:
            return
        remaining = tuple(name for name in ALL_MANAGED_TOOLS if name not in self._tools_ready)
        if not remaining:
            return

        self._tool_setup_stop.clear()
        self._update_tool_setup(state="working", current=remaining[0], phase="waiting",
                                received=0, total=0, error="", cancelling=False)

        def run():
            state, error = "ready", ""
            try:
                ensure_tools(remaining, should_stop=self._tool_setup_stop.is_set,
                             progress=lambda event: self._post(self._apply_tool_progress, event))
            except InterruptedError:
                state = "cancelled"
            except (OSError, RuntimeError) as problem:
                state, error = "error", str(problem)
            self._post(self._finish_tool_setup, self._detect_tools(), state, error)

        self._pool.submit(run)

    def _apply_tool_progress(self, event):
        if self._tool_setup["state"] != "working":
            return
        current = next((name for name in ALL_MANAGED_TOOLS if name.lower() == event.tool.lower()), event.tool)
        package_tools = ("ffmpeg", "ffprobe") if current == "ffmpeg" else (current,)
        if event.phase == "ready":
            self._tools_ready.update(package_tools)
        self._update_tool_setup(busy_tools=package_tools, current=current, phase=event.phase,
                                received=event.completed, total=event.total)

    def _finish_tool_setup(self, ready, state, error):
        self._tools_ready = ready
        if state == "ready" and len(ready) < len(ALL_MANAGED_TOOLS):
            state, error = "error", tr("Не удалось проверить установленные инструменты. Повторите попытку.")
        if len(ready) == len(ALL_MANAGED_TOOLS):
            state, error = "ready", ""
        if ready.issuperset(RECORDING_TOOLS):
            self._auto_record_missing_tools_notified = False
        self._update_tool_setup(state=state, current="", phase="", received=0, total=0,
                                error=error, cancelling=False)
        if state == "ready" and not self._closing:
            self._check_auto_record()

    @Slot()
    def cancelToolSetup(self):
        if self._tool_setup["state"] == "working":
            self._tool_setup_stop.set()
            self._update_tool_setup(cancelling=True)

    def _tools_available_for(self, names, *, interactive=True):
        if self._tool_setup["state"] == "unavailable" or self._tools_ready.issuperset(names):
            return True
        if not interactive:
            if self._tool_setup["state"] == "checking":
                self._tools_ready = self._detect_tools()
                if self._tools_ready.issuperset(names):
                    return True
            if not self._auto_record_missing_tools_notified:
                self._auto_record_missing_tools_notified = True
                self._notify(tr("Для автозаписи не хватает инструментов. Откройте «Инструменты для записи» в настройках."))
            return False
        self.openToolSetup()
        return False

    def _launcher_command(self, windowed=False):
        if getattr(sys, "frozen", False):
            return [sys.executable]
        python = sys.executable
        if windowed and sys.platform == "win32":
            pythonw = Path(python).with_name("pythonw.exe")
            if pythonw.is_file():
                python = str(pythonw)
        return [python, str(self.directory / "stream_chat_recorder_gui.py")]

    def _cli_command(self):
        if getattr(sys, "frozen", False):
            return [sys.executable]
        return [sys.executable, str(self.directory / "stream_chat_recorder.py")]

    @Slot(str, bool)
    def startRecording(self, login, wait):
        self._start_recording(login, wait, auto_started=False)

    def _start_recording(self, login, wait, *, auto_started=False):
        if self._closing or login not in self._history or login in self._record_jobs:
            return
        self._chat_positions = load_all_chat_positions()
        streamer_chat_enabled = streamer_chat_preference(self._chat_positions, login)
        chat_enabled = bool(self._settings["record_chat"]) and streamer_chat_enabled
        required = ALL_MANAGED_TOOLS if chat_enabled else RECORDING_TOOLS
        if not self._tools_available_for(required, interactive=not auto_started):
            return
        if not auto_started:
            self._auto_record_suppressed.pop(login, None)
        folder = self._folder(login)
        stream_id = (self._info.get(login) or {}).get("stream_id")
        state = RecordingState(
            uuid.uuid4().hex, Path(folder), "waiting" if wait else "checking",
            started_from_wait=bool(wait), auto_started=bool(auto_started), stream_id=stream_id,
        )
        if auto_started:
            state.log.append(tr('Автозапись: обнаружен эфир {0}').format(login))
        else:
            state.log.append(tr('Запуск ожидания эфира {0}').format(login) if wait else tr('Запуск записи {0}').format(login))
        command = self._cli_command() + ["--record", login, "--skip-chat-gui", "--output-dir",
                                         folder, "--record-session-id", state.session_id]
        if wait:
            command.append("--wait")
        quality = self._settings["recording_quality"]
        if quality != DEFAULT_RECORDING_QUALITY:
            command.extend(["--record-quality", quality])
        direct = self._settings["direct_recording"]
        if direct:
            command.append("--record-direct")
        if self._settings.get("delete_source_after_chat"):
            command.append("--delete-source-after-chat")
        if self._settings.get("cleanup_recording_artifacts"):
            command.append("--cleanup-recording-artifacts")
        environment = os.environ.copy()
        environment[TOOL_DOWNLOADS_ENV] = "0"
        environment.update(STREAMCHATRECORDER_NO_WINDOW="1", PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8",
                           STREAMCHATRECORDER_RECORD_CHAT="1" if chat_enabled else "0",
                           STREAMCHATRECORDER_DOWNLOAD_DIR=folder,
                           STREAMCHATRECORDER_PARENT_PID=str(os.getpid()))
        state.log.append(tr("Режим записи: напрямую") if direct else tr("Режим записи: автоопределение маршрута"))
        if self._chat_positions is None and self._settings["record_chat"]:
            state.log.append(tr("Не удалось прочитать настройки чата. Видео записывается без чата."))
        elif not streamer_chat_enabled:
            state.log.append(tr('Запись чата для {0} отключена в профиле стримера').format(login))
        elif not self._settings["record_chat"]:
            state.log.append(tr("Запись чата отключена в общих настройках"))
        try:
            self._spawn(command, environment,
                        lambda lines: self._update_recording(login, state, lines),
                        lambda code: self._finish_recording(login, state, code))
        except (OSError, RuntimeError) as error:
            state.log.append(str(error))
            state.finish(1)
        else:
            self._record_jobs[login] = state
        self._records[login] = state
        self._publish_channels()
        if self._log_login == login:
            self._log_cleared_at = ""
            self._emit_log_changed()

    def _spawn(self, command, environment, on_lines, on_exit, *, show_window=False):
        def run():
            result = 1
            try:
                startup = None
                if show_window and sys.platform == "win32":
                    # Keep console creation disabled, but show the editor's Qt window.
                    startup = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=1)
                with subprocess.Popen(command, cwd=self.directory, env=environment, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, creationflags=NO_WINDOW, startupinfo=startup) as child:
                    # Queue only batched output. Never wait on the UI thread.
                    for batch in _pipe_batches(child.stdout):
                        self._post(on_lines, batch)
                    result = child.wait()
            except OSError as error:
                self._post(on_lines, [str(error)])
            finally:
                self._post(on_exit, result)
        threading.Thread(target=run, name="StreamChatRecorderChild", daemon=True).start()

    def _mark_recorded(self, login):
        try:
            channels.add_or_bump_streamer(login, mark_recorded=True)
        except OSError:
            return
        self._history_changed()

    def _update_recording(self, login, state, lines):
        if self._record_jobs.get(login) is not state:
            return
        had_media = state.has_media
        for line in lines:
            state.consume(line)
        if state.has_media and not had_media:
            self._mark_recorded(login)
        if not self._closing:
            if state.stage == "recording" and not state.recording_notified and (state.started_from_wait or state.auto_started):
                state.recording_notified = True
                name = self._display_name(login)
                body = tr("Автоматическая запись эфира запущена.") if state.auto_started else tr("Эфир начался, идёт запись.")
                self._send_notification(tr('{0} · Запись началась').format(name), body, category="process", sound=False)
            if state.stage in {"rendering", "compositing"} and not state.processing_notified:
                state.processing_notified = True
                name = self._display_name(login)
                self._send_notification(
                    tr('{0} · Обработка записи').format(name),
                    tr("Идёт рендер и наложение чата на видео."),
                    category="process",
                    sound=False,
                )
        self._channels_dirty = True
        if self._log_login == login:
            self._log_dirty = True

    def _finish_recording(self, login, state, returncode):
        if self._record_jobs.get(login) is not state:
            return
        self._record_jobs.pop(login)
        state.finish(returncode)
        if state.reason == "tool_setup":
            self._scan_tool_setup()
        if state.has_media:
            self._mark_recorded(login)
        elif state.ended_offline:
            if login in self._history:
                self._info.setdefault(login, {})["is_live"] = False
            self._notify(tr('Стример {0} сейчас не в эфире. Для записи при запуске используйте «Ждать».').format(login))
        if self._history.get(login, {}).get("auto_record"):
            sid = state.stream_id or (self._info.get(login) or {}).get("stream_id")
            if state.stop_requested:
                self._auto_record_suppressed[login] = {"stream_id": sid, "until": float("inf")}
            elif state.stage == "ended":
                self._auto_record_suppressed[login] = {"stream_id": sid, "until": monotonic() + 180.0}
            elif state.ended_offline:
                self._auto_record_suppressed[login] = {"stream_id": sid, "until": monotonic() + 90.0}
            elif state.stage in ("error", "incomplete"):
                self._auto_record_suppressed[login] = {"stream_id": None, "until": monotonic() + 120.0}
        if not self._closing:
            name = self._display_name(login)
            if state.stage == "ended" and state.has_media:
                if state.reason == "chat_empty":
                    body = tr("Исходное видео сохранено. Сообщений чата не найдено.")
                elif state.saved_file:
                    body = Path(state.saved_file).name
                else:
                    body = tr("Файлы записи сохранены.")
                self._send_notification(tr('{0} · Запись завершена').format(name), body, category="process", sound=True)
            elif state.stage == "incomplete":
                self._send_notification(tr('{0} · Завершено частично').format(name), state.presentation()[1], category="process", sound=True)
            elif state.stage == "error" and state.reason != "tool_setup":
                self._send_notification(tr('{0} · Ошибка записи').format(name), state.presentation()[1], category="process", sound=True)
        self._publish_channels()
        if self._log_login == login:
            self._emit_log_changed()
        self._scan_if_visible()

    @Slot(str)
    def stopRecording(self, login):
        state = self._record_jobs.get(login)
        if state is None or state.stage not in CAPTURE_STAGES:
            return
        path = Path(tempfile.gettempdir()) / f"stop_{state.session_id}.flag"
        try:
            path.write_text(str(os.getpid()), encoding="ascii")
        except OSError as error:
            self._notify(tr('Не удалось завершить запись. {0}').format(error))
            return
        state.stop_requested = True
        if self._history.get(login, {}).get("auto_record"):
            sid = state.stream_id or (self._info.get(login) or {}).get("stream_id")
            self._auto_record_suppressed[login] = {"stream_id": sid, "until": float("inf")}
        state.transition("stopping")
        if state.has_media:
            state.detail = tr("Сохраняем записанные части")
        self._publish_channels()

    @Slot(str)
    def showLog(self, login):
        self._log_login = login
        self._log_cleared_at = ""
        self._emit_log_changed()

    @Slot()
    def clearLog(self):
        state = self._records.get(self._log_login)
        self._log_cleared_at = state.log[-1] if state and state.log else ""
        self._emit_log_changed()

    @Slot(bool)
    def setSessionsVisible(self, visible):
        self._sessions_visible = visible
        if not visible:
            self._clear_session_cleanup_preview()
        self._scan_if_visible()

    def _scan_if_visible(self):
        if self._sessions_visible:
            self.refreshSessions()

    @Slot()
    def refreshSessions(self):
        if self._sessions_busy or self._closing or self._session_cleanup_busy or self._session_cleanup_token:
            return
        self._sessions_busy = True
        self.sessionsBusyChanged.emit()
        self._pool.submit(self._scan_sessions)

    def _scan_sessions(self):
        rows, error = [], ""
        try:
            rows = [present_session(row) for row in recording_sessions.list_sessions()]
        except (OSError, ValueError) as exc:
            error = str(exc)
        self._post(self._set_sessions, rows, error)

    def _set_sessions(self, rows, error):
        self._sessions_busy = False
        self.sessionsBusyChanged.emit()
        if error:
            self._notify(tr('Не удалось прочитать журнал сессий. {0}').format(error))
            return
        rows = [self._session_row(row) for row in rows]
        if rows != self._session_rows:
            self._session_rows = rows
            self.sessionsChanged.emit()

    def _recovery_snapshot(self, session_id):
        job = self._recovery_jobs.get(session_id)
        return job.snapshot() if isinstance(job, RecoveryState) else None

    def _recovery_for_channel(self, login):
        for job in self._recovery_jobs.values():
            if isinstance(job, RecoveryState) and job.channel == login:
                return job
        return None

    def _sync_session_rows(self):
        updated = [self._session_row(item) for item in self._session_rows]
        if updated != self._session_rows:
            self._session_rows = updated
            self.sessionsChanged.emit()

    def _publish_recoveries(self):
        rows = []
        for sid, job in self._recovery_jobs.items():
            if isinstance(job, RecoveryState):
                snap = job.snapshot()
                if job.channel and job.channel in self._history:
                    snap["displayName"] = self._display_name(job.channel)
                else:
                    snap["displayName"] = job.display_channel or sid[:8]
                rows.append(snap)
            else:
                row = self._session_by_id(sid)
                label = (row or {}).get("channel") or sid[:8]
                rows.append({
                    "session_id": sid,
                    "channel": label.lower() if isinstance(label, str) else "",
                    "displayChannel": label,
                    "displayName": label,
                    "stage": "preparing",
                    "stageLabel": tr("Обработка"),
                    "stageDetail": tr("Идёт повторная обработка сессии"),
                    "partLabel": "",
                    "partIndex": 0,
                    "partTotal": 0,
                    "partName": "",
                    "progress": -1.0,
                    "progressText": "",
                    "indeterminate": True,
                })
        if rows != self._active_recoveries:
            self._active_recoveries = rows
            self.activeRecoveriesChanged.emit()

    def _session_row(self, row):
        if row["session_id"] in self._recovery_jobs:
            return apply_recovery_progress(row, self._recovery_snapshot(row["session_id"]))
        return row

    def _session_by_id(self, session_id):
        return next((row for row in self._session_rows if row["session_id"] == session_id), None)

    def _busy_session_ids(self):
        return {state.session_id for state in self._record_jobs.values()} | self._recovery_jobs.keys()

    def _clear_session_cleanup_preview(self):
        self._session_cleanup_token = ""
        self._session_cleanup_plan = None
        if self._session_cleanup_preview:
            self._session_cleanup_preview = {}
            self.sessionCleanupPreviewChanged.emit()

    def _set_session_cleanup_busy(self, busy):
        self._session_cleanup_busy = busy
        self.sessionCleanupBusyChanged.emit()

    @Slot(str, bool)
    def requestSessionCleanup(self, session_id, include_files):
        if self._closing or self._sessions_busy or self._session_cleanup_busy or self._session_cleanup_token:
            return
        if session_id and self._session_by_id(session_id) is None:
            self._notify(tr("Сессия уже отсутствует в списке."))
            return
        token = uuid.uuid4().hex
        self._session_cleanup_token = token
        self._set_session_cleanup_busy(True)
        selection = (session_id,) if session_id else None
        self._pool.submit(self._prepare_session_cleanup, token, selection, include_files,
                          self._busy_session_ids())

    def _prepare_session_cleanup(self, token, selection, include_files, busy_ids):
        try:
            plan = plan_session_cleanup(selection, include_files=include_files, busy_ids=busy_ids)
        except (OSError, ValueError) as error:
            self._post(self._show_session_cleanup, token, None, {}, str(error))
            return
        files = [file for entry in plan.entries for file in entry.files]
        preview = dict(token=token, count=len(plan.entries), fileCount=len(files),
                       files=[f.path for f in files], includeFiles=include_files, all=selection is None,
                       skipped=len(plan.skipped),
                       skippedDetails=[f"{session_id} — {reason}" for session_id, reason in plan.skipped])
        self._post(self._show_session_cleanup, token, plan, preview, "")

    def _show_session_cleanup(self, token, plan, preview, error):
        self._set_session_cleanup_busy(False)
        if self._closing or token != self._session_cleanup_token:
            return
        if error:
            self._clear_session_cleanup_preview()
            self._notify(tr('Не удалось подготовить очистку. {0}').format(error))
            return
        self._session_cleanup_plan = plan
        self._session_cleanup_preview = preview
        self.sessionCleanupPreviewChanged.emit()

    @Slot(str)
    def cancelSessionCleanup(self, token):
        if token and token == self._session_cleanup_token:
            self._clear_session_cleanup_preview()

    @Slot(str)
    def confirmSessionCleanup(self, token):
        if (self._closing or self._session_cleanup_busy or not token or token != self._session_cleanup_token
                or self._session_cleanup_plan is None or not self._session_cleanup_plan.entries):
            return
        plan = self._session_cleanup_plan
        self._set_session_cleanup_busy(True)
        self._clear_session_cleanup_preview()
        self._pool.submit(self._run_session_cleanup, plan, self._busy_session_ids())

    def _run_session_cleanup(self, plan, busy_ids):
        try:
            result = execute_session_cleanup(plan, _move_session_file_to_trash, busy_ids=busy_ids)
        except (OSError, ValueError) as error:
            message = tr('Очистка прервана. {0}').format(error)
        else:
            media = {file.path for entry in plan.entries for file in entry.files if file.kind not in {"journal", "recovery"}}
            message = tr('Сессий убрано из списка: {0}.').format(len(result.removed_sessions))
            if plan.include_files:
                message += tr(' Файлов записи и чата в корзине: {0}.').format(len(media.intersection(result.moved_files)))
            if result.skipped:
                reasons = " ".join(dict.fromkeys(reason for _, reason in result.skipped))
                message += tr(' Пропущено сессий: {0}. {1}').format(len(result.skipped), reasons)
        self._post(self._finish_session_cleanup, message)

    def _finish_session_cleanup(self, message):
        self._set_session_cleanup_busy(False)
        self._notify(message)
        self.refreshSessions()

    def _update_recovery(self, session_id, job, lines):
        if self._recovery_jobs.get(session_id) is not job:
            return
        before = job.snapshot()
        for line in lines:
            job.consume(line)
        if job.snapshot() != before:
            self._sessions_dirty = True
            self._recoveries_dirty = True
            if job.channel in self._history and job.channel not in self._record_jobs:
                self._channels_dirty = True

    def _finish_recovery(self, session_id, job, code):
        if self._recovery_jobs.get(session_id) is not job:
            return
        self._recovery_jobs.pop(session_id, None)
        if code:
            self._scan_tool_setup()
        last_line = job.error_tail[-1] if job.error_tail else ""
        self._notify(
            tr('Ошибка повторной обработки. {0}').format(last_line) if code
            else tr("Повторная обработка завершена.")
        )
        if not self._closing:
            channel = job.display_channel or session_id
            if code:
                self._send_notification(
                    tr('{0} · Ошибка обработки').format(channel),
                    last_line or tr("Повторная обработка завершилась с ошибкой."),
                    category="process",
                    sound=True,
                )
            else:
                self._send_notification(
                    tr('{0} · Обработка завершена').format(channel),
                    tr("Повторная обработка завершена."),
                    category="process",
                    sound=True,
                )
        if code == 0 and job.channel:
            rec = self._records.get(job.channel)
            if rec is not None and not rec.active and rec.session_id == session_id and rec.stage in {"incomplete", "error"}:
                rec.transition("ended", has_media=True)
                rec.detail = tr("Повторная обработка завершена")
        self._recoveries_dirty = False
        self._publish_recoveries()
        if job.channel in self._history:
            self._publish_channels()
        self.refreshSessions()

    @Slot(str)
    def processSession(self, session_id):
        if self._closing or self._session_cleanup_busy or session_id in self._recovery_jobs:
            return
        if any(state.session_id == session_id for state in self._record_jobs.values()):
            self._notify(tr("Эта запись ещё работает. Дождитесь завершения."))
            return
        row = self._session_by_id(session_id)
        if not row or not row["can_retry"]:
            self._notify(tr("Эта сессия пока недоступна для повторной обработки."))
            return
        if not self._tools_available_for(CHAT_RENDERING_TOOLS):
            return
        raw_channel = str(row.get("channel") or "").strip()
        login = raw_channel.lower() if LOGIN.fullmatch(raw_channel.lower()) else ""
        job = RecoveryState(
            session_id=session_id,
            channel=login,
            display_channel=raw_channel or session_id[:8],
        )
        try:
            env = dict(os.environ, STREAMCHATRECORDER_NO_WINDOW="1", PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
            env[TOOL_DOWNLOADS_ENV] = "0"
            self._spawn(
                self._cli_command() + ["--process-session-id", session_id],
                env,
                lambda lines: self._update_recovery(session_id, job, lines),
                lambda code: self._finish_recovery(session_id, job, code),
            )
        except (OSError, RuntimeError) as error:
            self._notify(tr('Не удалось запустить обработку. {0}').format(error))
            return
        self._recovery_jobs[session_id] = job
        self._sync_session_rows()
        self._publish_recoveries()
        if job.channel in self._history and job.channel not in self._record_jobs:
            self._publish_channels()
        self._notify(tr("Повторная обработка запущена."))

    @Slot(str, bool)
    def setPreference(self, key, value):
        if key != "autostart" and key not in PREFERENCE_KEYS:
            return
        if self._settings[key] == value:
            return
        try:
            if key == "autostart":
                command = ([str(launcher_executable())] if getattr(sys, "frozen", False)
                           else self._launcher_command(windowed=True))
                windows_startup.set_autostart(value, argv=[*command, "--tray"])
            else:
                save_gui_settings({key: value})
        except (OSError, ValueError) as error:
            self._notify(tr('Не удалось сохранить настройки. {0}').format(error))
            self.settingsChanged.emit()
            return
        self._settings[key] = value
        self.settingsChanged.emit()
        if key == "pin_streamers":
            self.shouldOfferPinningChanged.emit()
            self._publish_channels()

    @Slot(str)
    def setRecordingQuality(self, quality):
        if quality not in RECORDING_QUALITIES or quality == self._settings["recording_quality"]:
            return
        try:
            save_gui_settings({"recording_quality": quality})
        except (OSError, ValueError) as error:
            self._notify(tr('Не удалось сохранить качество записи. {0}').format(error))
            self.settingsChanged.emit()
            return
        self._settings["recording_quality"] = quality
        self.settingsChanged.emit()

    @Slot()
    def acceptPinOffer(self):
        try:
            save_gui_settings({"pin_streamers": True, "pin_prompt_dismissed": True})
        except (OSError, ValueError) as error:
            self._notify(tr('Не удалось сохранить настройки. {0}').format(error))
            return
        self._settings["pin_streamers"] = True
        self._settings["pin_prompt_dismissed"] = True
        self.settingsChanged.emit()
        self.shouldOfferPinningChanged.emit()
        self._publish_channels()

    @Slot()
    def dismissPinOffer(self):
        try:
            save_gui_settings({"pin_prompt_dismissed": True})
        except (OSError, ValueError) as error:
            self._notify(tr('Не удалось сохранить настройки. {0}').format(error))
            return
        self._settings["pin_prompt_dismissed"] = True
        self.settingsChanged.emit()
        self.shouldOfferPinningChanged.emit()

    @Slot(str)
    def setDefaultPriority(self, priority):
        try:
            canonical = set_default_priority(priority)
        except (OSError, ValueError):
            self.settingsChanged.emit()
            self.priorityFeedback.emit(tr("Не удалось сохранить приоритет по умолчанию."), True)
            return
        self._settings["default_priority"] = canonical
        self.settingsChanged.emit()
        self.priorityFeedback.emit("", False)

    @Slot()
    def applyPriorityToAllStreamers(self):
        priority = self._settings.get("default_priority") or get_default_priority()
        try:
            count = apply_default_priority_to_all(priority)
        except (OSError, ValueError):
            self.priorityFeedback.emit(tr("Не удалось изменить приоритет в сохранённых профилях."), True)
            return
        label = tr(PRIORITY_LABELS.get(priority, priority))
        if count > 0:
            self.priorityFeedback.emit(tr('Приоритет «{0}» применён к сохранённым профилям ({1}).').format(label, count), False)
        else:
            self.priorityFeedback.emit(tr("Сохранённых профилей чата пока нет."), False)

    @Slot(int, int)
    def saveWindowSize(self, width, height):
        if self._window_fit is not None and self._window_fit.adjusted_size == QSize(width, height):
            return
        width = max(MIN_WINDOW_WIDTH, int(width))
        height = max(MIN_WINDOW_HEIGHT, int(height))
        if width == self._window_width and height == self._window_height:
            return
        self._window_width = width
        self._window_height = height
        try:
            save_gui_settings({"window_width": width, "window_height": height})
        except (OSError, ValueError):
            pass

    @Slot()
    def chooseGlobalDirectory(self):
        value = QFileDialog.getExistingDirectory(None, tr("Общая папка записей"), self._download)
        if not value:
            return
        target = config_path("settings.json")
        source = target if target.is_file() else self._resource("config/settings.json")
        try:
            data = json.loads(source.read_text(encoding="utf-8-sig")) if source.is_file() else {}
            data["DEFAULT_DIRECTORY"] = os.path.normpath(value)
            _write_settings_json(str(target), data, indent=4)
        except (OSError, ValueError, TypeError) as error:
            self._notify(tr('Не удалось сохранить папку записей. {0}').format(error))
            return
        self._download = data["DEFAULT_DIRECTORY"]
        self.downloadDirectoryChanged.emit()

    @Slot(str)
    def chooseChannelDirectory(self, login):
        if login not in self._history:
            return
        value = QFileDialog.getExistingDirectory(None, tr('Папка записей {0}').format(login), self._folder(login))
        if value:
            self._save_folder(login, os.path.normpath(value))

    @Slot(str)
    def resetChannelDirectory(self, login):
        if login in self._history:
            self._save_folder(login, "")

    @Slot(str)
    def togglePinChannel(self, login):
        if self._closing:
            return
        clean = login.strip().lower()
        if clean not in self._history:
            return
        target = not bool(self._history[clean].get("pinned"))
        try:
            channels.set_streamer_pinned(clean, target)
            self._history_changed()
        except OSError as error:
            self._notify(tr('Не удалось сохранить закрепление стримера. {0}').format(error))

    @Slot(str)
    def toggleChannelAutoRecord(self, login):
        if self._closing:
            return
        clean = login.strip().lower()
        if clean not in self._history:
            return
        target = not bool(self._history[clean].get("auto_record"))
        try:
            channels.set_streamer_auto_record(clean, target)
        except OSError as error:
            self._notify(tr('Не удалось сохранить автозапись для {0}. {1}').format(clean, error))
            return
        self._auto_record_suppressed.pop(clean, None)
        self._history_changed()
        self._notify(
            tr('Автозапись для {0} включена.').format(clean) if target
            else tr('Автозапись для {0} отключена.').format(clean)
        )
        if target:
            self._check_auto_record()

    def _save_folder(self, login, path):
        try:
            channels.set_streamer_download_dir(login, path)
            self._history_changed()
        except OSError as error:
            self._notify(tr('Не удалось сохранить папку стримера. {0}').format(error))

    def _open(self, path):
        if not path or not Path(path).exists():
            self._notify(tr("Файл или папка недоступны."))
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self._notify(tr("Windows не смогла открыть файл или папку."))

    @Slot(str)
    def openFolder(self, login):
        self._open(self._folder(login))

    @Slot(str)
    def openRecording(self, login):
        state = self._records.get(login)
        self._open(state.saved_file if state else "")

    @Slot(str)
    def openSessionFile(self, session_id):
        row = self._session_by_id(session_id)
        self._open(row.get("output_path", "") if row else "")

    @Slot(str)
    def openSessionFolder(self, session_id):
        row = self._session_by_id(session_id)
        path = row.get("output_path") if row else ""
        self._open(Path(path).parent if path else "")

    @Slot()
    def openChangelog(self):
        self._open(get_changelog_path())

    @Slot(str, result=bool)
    def copyToClipboard(self, text):
        if not text:
            return False
        app = QApplication.instance()
        if app is None:
            return False
        clipboard = app.clipboard()
        if clipboard is None:
            return False
        clipboard.setText(text)
        return True

    @Slot(str)
    def toggleChannelChat(self, login):
        login = login.strip().lower()
        if login not in self._history:
            return
        try:
            new_state = toggle_streamer_chat_enabled(login)
        except (OSError, ValueError) as error:
            self._notify(tr('Не удалось изменить запись чата для {0}. {1}').format(login, error))
            return
        self._refresh_chat_profiles()
        state_str = tr("включена") if new_state else tr("отключена")
        self._notify(tr('Запись чата для {0} {1}.').format(login, state_str))

    @Slot(str, bool)
    def setChannelChatEnabled(self, login, enabled):
        login = login.strip().lower()
        if login not in self._history:
            return
        try:
            new_state = set_streamer_chat_enabled(login, bool(enabled))
        except (OSError, ValueError) as error:
            self._notify(tr('Не удалось изменить запись чата для {0}. {1}').format(login, error))
            return
        self._refresh_chat_profiles()
        state_str = tr("включена") if new_state else tr("отключена")
        self._notify(tr('Запись чата для {0} {1}.').format(login, state_str))

    @Slot(str)
    def openChatEditor(self, login):
        if login not in self._history:
            return
        command = [*self._launcher_command(windowed=True), "--chat-gui", login]
        errors = []
        def finished(code):
            if code:
                detail = ANSI.sub("", errors[-1]).strip() if errors else ""
                self._notify(tr('Не удалось открыть редактор чата. {0}').format(detail).strip())
            else:
                self._refresh_chat_profiles()
        try:
            self._spawn(command, dict(os.environ, PYTHONIOENCODING="utf-8"), errors.extend, finished, show_window=True)
        except (OSError, RuntimeError) as error:
            self._notify(tr('Не удалось открыть редактор чата. {0}').format(error))

    def _send_notification(self, title, message, *, test=False, category="live", sound=None):
        if category == "process":
            if not self._settings["process_notifications"]:
                return
            visual_enabled = True
        elif test:
            visual_enabled = bool(self._settings["live_notifications"] or self._settings["process_notifications"])
        else:
            visual_enabled = bool(self._settings["live_notifications"])

        play_sound = bool(self._settings["live_sound"]) and (True if sound is None else bool(sound))
        if play_sound:
            if sys.platform == "win32":
                import winsound
                try:
                    winsound.PlaySound("SystemAsterisk", winsound.SND_ALIAS | winsound.SND_ASYNC)
                except RuntimeError:
                    QApplication.beep()
            else:
                QApplication.beep()
        if visual_enabled:
            def visual():
                if not self._tray.notify(title, message) and test:
                    self._post(self._notify, tr("Windows не показала уведомление."))
            self._tray_pool.submit(visual)

    @Slot()
    def testNotification(self):
        self._send_notification(APP_NAME, tr("Проверка уведомления о начале эфира"), test=True)

    @Slot()
    def requestTray(self):
        if (self._closing or self._tray_pending or not self._settings["hide_to_tray"]
                or self._tool_setup["state"] == "working"):
            return
        self._start_tray()

    def _start_tray(self):
        self._tray_pending = True
        self._tray_pool.submit(lambda: self._post(self._tray_ready, self._tray.start()))

    def _tray_ready(self, available):
        if not self._tray_pending:
            return
        self._tray_pending = False
        if self._closing:
            return
        if available:
            if self._tool_setup["state"] != "working":
                self.hideWindow.emit()
        elif self._tray_exit_on_failure:
            self._ask_exit()
        else:
            self.showWindow.emit()
            self._notify(tr("Значок в трее недоступен."))
        self._tray_exit_on_failure = False

    def _restore_window(self):
        self._tray_pending = False
        self._tray_exit_on_failure = False
        self.showWindow.emit()

    @Slot()
    def requestClose(self):
        if self._tool_setup["state"] == "working":
            self.cancelToolSetup()
            return
        if self._settings["hide_to_tray"] and not self._closing:
            self._tray_exit_on_failure = True
            self.requestTray()
        else:
            self._ask_exit()

    def _ask_exit(self):
        if self._closing:
            return
        self._restore_window()
        if self._record_jobs or self._recovery_jobs:
            self.confirmExitRequested.emit(
                tr("Остановить запись и ожидание, дождаться сохранения и обработки файлов, затем закрыть Stream & Chat Recorder?")
                if any(state.stage in CAPTURE_STAGES for state in self._record_jobs.values()) else
                tr("Дождаться завершения обработки файлов, затем закрыть Stream & Chat Recorder?"))
        else:
            self.confirmExit()

    @Slot()
    def confirmExit(self):
        for login in tuple(self._record_jobs):
            self.stopRecording(login)
        self._closing = True
        self.cancelToolSetup()
        self._clear_session_cleanup_preview()
        if self._record_jobs or self._recovery_jobs or self._session_cleanup_busy:
            self._notify(tr("Stream & Chat Recorder закроется после завершения активных задач."))
        self._check_exit()

    def _check_exit(self):
        if (self._closing and self._tool_setup["state"] != "working"
                and not (self._record_jobs or self._recovery_jobs or self._session_cleanup_busy)):
            self._event_timer.stop()
            self._tray_pool.submit(self._tray.stop)
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._tray_pool.shutdown(wait=False)
            self.allowClose.emit()
            QApplication.quit()


def run_launcher(directory, *, start_in_tray=False):
    instance = WindowsGuiInstance(data_dir(), activate_existing=not start_in_tray)
    if not instance.is_primary:
        return 0
    try:
        set_windows_app_identity()
        app = QApplication([sys.argv[0]])
        app.setApplicationName(APP_NAME)
        app.setApplicationVersion(DISPLAY_VERSION)
        app.setQuitOnLastWindowClosed(False)
        resource_root = resource_path()
        app.setWindowIcon(QIcon(str(resource_root / "assets" / "icon.ico")))
        install_qml_translation(app)
        QQuickStyle.setStyle("Basic")
        engine = QQmlApplicationEngine()
        launcher = Launcher(directory, instance)
        engine.rootContext().setContextProperty("backend", launcher)
        engine.load(QUrl.fromLocalFile(str(resource_root / "qml" / "Main.qml")))
        windows = engine.rootObjects()
        if not windows:
            return 1
        launcher._window_fit = WorkAreaFit(windows[0], QSize(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT))
        if start_in_tray:
            launcher._start_tray()
        else:
            launcher.showWindow.emit()
        return app.exec()
    finally:
        instance.close()
