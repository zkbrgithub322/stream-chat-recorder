"""Tests for live stage, part, and percentage progress during session reprocessing."""

from contextlib import ExitStack
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import stream_chat_recorder_gui as gui_entry
from lib.i18n import tr
from lib.launcher_recording import RecordingState, RecoveryState
from lib.session_recovery_gui import apply_recovery_progress, present_session

try:
    from PySide6.QtCore import QMetaObject, QObject, QPointF, Qt, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from lib import qt_launcher
except ModuleNotFoundError as error:
    if error.name != "PySide6":
        raise
    QApplication = None


def _wait_until(predicate, timeout_ms=2000):
    deadline = time.monotonic() + timeout_ms / 1000.0
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        QTest.qWait(20)
    return True


def _find_visual_item(item, name):
    if item is None:
        return None
    if item.objectName() == name:
        return item
    for child in item.childItems():
        found = _find_visual_item(child, name)
        if found is not None:
            return found
    return None


def _find_visual_items(item, name, result=None):
    if result is None:
        result = []
    if item is None:
        return result
    if item.objectName() == name:
        result.append(item)
    for child in item.childItems():
        _find_visual_items(child, name, result)
    return result


class RecoveryStateParsingTests(unittest.TestCase):
    def test_parses_all_stages_parts_fallback_and_keeps_percent_out_of_text(self):
        job = RecoveryState(session_id="1" * 32, channel="alice", display_channel="Alice")
        initial = job.snapshot()
        self.assertEqual(initial["stage"], "preparing")
        self.assertEqual(initial["stageLabel"], tr("Подготовка"))
        self.assertEqual(initial["progress"], -1.0)
        self.assertEqual(initial["progressText"], "")
        self.assertTrue(initial["indeterminate"])
        self.assertNotIn("%", initial["stageLabel"])
        self.assertNotIn("%", initial["stageDetail"])

        job.consume("  [CHAT_PART] part=1 total=2 file=alice - Live - 2026-12-04 [id]_part1.mp4")
        self.assertEqual(job.error_tail, [])
        self.assertEqual(list(job.log), [])
        job.consume("  === Processing chat for: alice - Live - 2026-12-04 [id]_part1.mp4 ===")
        s1 = job.snapshot()
        self.assertEqual(s1["partIndex"], 1)
        self.assertEqual(s1["partTotal"], 2)
        self.assertEqual(s1["partLabel"], tr("Часть {0} из {1}").format(1, 2))
        self.assertEqual(s1["stage"], "preparing")
        self.assertEqual(job.error_tail, ["=== Processing chat for: alice - Live - 2026-12-04 [id]_part1.mp4 ==="])
        self.assertEqual(list(job.log), ["=== Processing chat for: alice - Live - 2026-12-04 [id]_part1.mp4 ==="])

        job.consume("  Converting chat for alice_part1.mp4 (delay offset: 8.0s)...")
        self.assertIn(tr("Конвертация чата"), job.snapshot()["stageDetail"])

        job.consume("  Converted chat JSON: 521 comments found for video timeframe")
        self.assertIn(tr("Чат подготовлен · запуск рендера"), job.snapshot()["stageDetail"])

        job.consume("  [1/2] Chat render: Loading emotes and badges...")
        s_load = job.snapshot()
        self.assertEqual(s_load["stage"], "rendering")
        self.assertEqual(s_load["stageLabel"], tr("Рендер чата"))
        self.assertTrue(s_load["indeterminate"])
        self.assertNotIn("%", s_load["stageDetail"])

        job.consume(
            "\033[93m  [1/2] TwitchDownloaderCLI online asset fetch failed; "
            "embedding badges/emotes via Python and retrying offline.\033[0m"
        )
        s_embed = job.snapshot()
        self.assertEqual(s_embed["stage"], "rendering")
        self.assertTrue(s_embed["indeterminate"])
        self.assertIn(tr("Загрузка значков и смайлов (автономный режим) · этап 1 из 2"), s_embed["stageDetail"])
        self.assertNotIn("%", s_embed["stageDetail"])

        job.consume("  Embedded chat assets via Python TLS: badges=16, first_party=6, third_party=0, bits=0")
        self.assertEqual(job.snapshot()["stage"], "rendering")
        self.assertTrue(job.snapshot()["indeterminate"])

        job.consume("\033[96m  [1/2] Chat render: [===-----------------]  14%\033[0m")
        s_r14 = job.snapshot()
        self.assertEqual(s_r14["stage"], "rendering")
        self.assertEqual(s_r14["progress"], 14.0)
        self.assertEqual(s_r14["progressText"], "14.0%")
        self.assertFalse(s_r14["indeterminate"])
        self.assertIn(tr("Часть {0} из {1}").format(1, 2), s_r14["stageDetail"])
        self.assertNotIn("%", s_r14["stageLabel"])
        self.assertNotIn("%", s_r14["stageDetail"])

        job.consume("  [1/2] Chat render: [====----------------]  20%")
        self.assertEqual(sum("[1/2] Chat render:" in line and "%" in line for line in job.log), 1)

        job.consume("  [1/2] Chat render complete: [====================] 100%")
        self.assertEqual(job.snapshot()["progress"], 100.0)
        self.assertEqual(job.snapshot()["progressText"], "100.0%")
        self.assertNotIn("%", job.snapshot()["stageDetail"])

        job.consume("  [2/2] Compositing chat onto video (overlay mode at X:0, Y:136 | NVENC | Low)...")
        s_comp_start = job.snapshot()
        self.assertEqual(s_comp_start["stage"], "compositing")
        self.assertEqual(s_comp_start["stageLabel"], tr("Сведение"))
        self.assertTrue(s_comp_start["indeterminate"])
        self.assertEqual(s_comp_start["progress"], -1.0)

        job.consume("  [2/2] Compositing: [========------------]  42.3% | 45:10 / 106:42 | 2.4x")
        s_comp = job.snapshot()
        self.assertEqual(s_comp["stage"], "compositing")
        self.assertEqual(s_comp["progress"], 42.3)
        self.assertEqual(s_comp["progressText"], "42.3%")
        self.assertFalse(s_comp["indeterminate"])
        self.assertIn(tr("Часть {0} из {1}").format(1, 2), s_comp["stageDetail"])
        self.assertIn("45:10 / 106:42", s_comp["stageDetail"])
        self.assertIn("2.4x", s_comp["stageDetail"])
        self.assertNotIn("%", s_comp["stageLabel"])
        self.assertNotIn("%", s_comp["stageDetail"])

        job.consume("  [2/2] Compositing: [==================--]  91.0% | 97:10 / 106:42 | 2.5x")
        self.assertEqual(sum("[2/2] Compositing:" in line and "%" in line for line in job.log), 1)

        job.consume("  [2/2] Compositing complete: [====================] 100% | 106:42 / 106:42")
        self.assertEqual(job.snapshot()["progress"], 100.0)
        self.assertEqual(job.snapshot()["progressText"], "100.0%")

        job.consume("  [CHAT_PART] part=2 total=2 file=alice_part2.mp4")
        s_p2 = job.snapshot()
        self.assertEqual(s_p2["partIndex"], 2)
        self.assertEqual(s_p2["partLabel"], tr("Часть {0} из {1}").format(2, 2))
        self.assertEqual(s_p2["stage"], "preparing")
        self.assertEqual(s_p2["progress"], -1.0)
        self.assertTrue(s_p2["indeterminate"])

        job.consume("  [2/2] Compositing: 01:23 processed | 1.5x")
        s_nodur = job.snapshot()
        self.assertEqual(s_nodur["stage"], "compositing")
        self.assertTrue(s_nodur["indeterminate"])
        self.assertIn("01:23 processed", s_nodur["stageDetail"])
        self.assertNotIn("%", s_nodur["stageDetail"])

        job.consume("Session processing failed: render timeout")
        self.assertEqual(job.error_tail[-1], "Session processing failed: render timeout")
        self.assertLessEqual(len(job.error_tail), 3)

    def test_processing_chat_fallback_without_marker_and_recording_state_compat(self):
        legacy = RecoveryState(session_id="2" * 32, channel="bob", display_channel="Bob")
        legacy.consume("  === Processing chat for: bob_part1.mp4 ===")
        self.assertEqual(legacy.part_index, 1)
        legacy.consume("  === Processing chat for: bob_part2.mp4 ===")
        self.assertEqual(legacy.part_index, 2)

        rec = RecordingState("3" * 32, Path("."), "finalizing", has_media=True)
        rec.consume("  [CHAT_PART] part=1 total=2 file=clip_part1.mp4")
        self.assertEqual(list(rec.log), [])
        rec.consume("[1/2] TwitchDownloaderCLI online asset fetch failed; embedding badges/emotes via Python and retrying offline.")
        self.assertEqual(rec.stage, "rendering")
        self.assertEqual(rec.detail, tr("Загрузка значков и смайлов · этап 1 из 2"))

    def test_session_presentation_preserves_backward_compat_and_strips_percent(self):
        base = {
            "session_id": "4" * 32,
            "channel": "alice",
            "created_wall_time": 1796411787.0,
            "state": "retry",
            "can_retry": True,
            "segments": [],
        }
        legacy_proc = present_session(base, processing=True)
        self.assertEqual(legacy_proc["state"], "processing")
        self.assertEqual(legacy_proc["stateLabel"], tr("Обработка"))
        self.assertFalse(legacy_proc["can_retry"])

        job = RecoveryState(session_id="4" * 32, channel="alice", display_channel="Alice")
        job.consume("[CHAT_PART] part=1 total=2 file=p1.mp4")
        job.consume("[2/2] Compositing: [========------------]  42.3% | 45:10 / 106:42 | 2.4x")
        snap = job.snapshot()

        presented = present_session(base)
        overlaid = apply_recovery_progress(presented, snap)
        self.assertEqual(overlaid["state"], "processing")
        self.assertEqual(overlaid["stateLabel"], tr("Сведение"))
        self.assertEqual(overlaid["partLabel"], tr("Часть {0} из {1}").format(1, 2))
        self.assertEqual(overlaid["progress"], 42.3)
        self.assertEqual(overlaid["progressText"], "42.3%")
        self.assertFalse(overlaid["can_retry"])
        self.assertIn(tr("Состояние  {0}").format(tr("Сведение")), overlaid["details"])
        self.assertNotIn(tr("Состояние  {0}").format(tr("Доступна повторная обработка")), overlaid["details"])
        self.assertNotIn("%", overlaid["details"])

        minimal_overlaid = apply_recovery_progress({"session_id": "5" * 32, "channel": "bob", "can_retry": True}, None)
        self.assertEqual(minimal_overlaid["state"], "processing")
        self.assertEqual(minimal_overlaid["stateLabel"], tr("Обработка"))
        self.assertTrue(minimal_overlaid["indeterminate"])


@unittest.skipIf(QApplication is None, "PySide6 Essentials required")
class LauncherAndQmlRecoveryProgressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        os.environ.setdefault("QT_QUICK_BACKEND", "software")
        cls.app = QApplication.instance() or QApplication(["Stream & Chat Recorder recovery progress tests"])

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="scr-v115-prog-")))
        self.data_dir = self.root / "profile"
        self.out_dir = self.root / "downloads"
        self.data_dir.mkdir()
        self.out_dir.mkdir()
        self.stack.enter_context(patch.dict(os.environ, {
            "STREAMCHATRECORDER_DATA_DIR": str(self.data_dir),
            "STREAMCHATRECORDER_DOWNLOAD_DIR": str(self.out_dir),
        }))
        self.history_file = self.data_dir / "config" / "streamers_history.json"
        self.history_file.parent.mkdir(parents=True)
        self.history_file.write_text(
            json.dumps([
                {"login": "bob", "display_name": "Bob", "last_recorded": "", "auto_record": False},
                {"login": "alice", "display_name": "Alice", "last_recorded": "", "auto_record": False},
            ]),
            encoding="utf-8",
        )
        self.gui_settings_file = self.data_dir / "config" / "gui_settings.json"
        self.positions_file = self.data_dir / "config" / "chat_positions.json"
        self.positions_file.write_text("{}", encoding="utf-8")
        self.stack.enter_context(patch.object(qt_launcher.channels, "get_history_file", return_value=str(self.history_file)))
        self.stack.enter_context(patch.object(qt_launcher.channels, "get_cached_avatar_path", return_value=str(self.root / "none.png")))
        self.stack.enter_context(patch.object(qt_launcher.windows_startup, "is_autostart_enabled", return_value=False))
        self.stack.enter_context(patch.object(gui_entry, "get_gui_config_path", return_value=str(self.gui_settings_file)))
        self.stack.enter_context(patch("lib.chat_position_gui.get_positions_config_path", return_value=str(self.positions_file)))
        self.stack.enter_context(patch.object(qt_launcher, "automatic_tools_enabled", return_value=False))
        self.stack.enter_context(patch.object(qt_launcher, "find_external_tool", return_value="tool.exe"))
        self.stack.enter_context(patch.object(qt_launcher, "WindowsTray"))
        self.stack.enter_context(patch.object(qt_launcher.recording_sessions, "list_sessions", return_value=[]))
        self.stack.enter_context(
            patch.object(
                qt_launcher.Launcher,
                "_spawn",
                side_effect=AssertionError("unexpected subprocess spawn in recovery progress test"),
            )
        )

    def _make_launcher(self):
        launcher = qt_launcher.Launcher(Path(__file__).resolve().parents[1], auto_refresh=False)
        self.addCleanup(launcher._event_timer.stop)
        self.addCleanup(launcher._status_timer.stop)
        self.addCleanup(launcher._session_timer.stop)
        self.addCleanup(launcher._pool.shutdown)
        self.addCleanup(launcher._tray_pool.shutdown)
        return launcher

    def _channel_row(self, launcher, login):
        rows = launcher.model._rows
        return next(row for row in rows if row["login"] == login)

    def test_launcher_tracks_live_recovery_priority_live_recording_and_compat(self):
        launcher = self._make_launcher()
        sid_alice = "a" * 32
        sid_other = "f" * 32
        raw_sessions = [
            {
                "session_id": sid_alice,
                "channel": "alice",
                "created_wall_time": 1796411787.0,
                "ended_wall_time": 1796419720.0,
                "status": "completed",
                "state": "error",
                "can_retry": True,
                "segments": [],
            },
            {
                "session_id": sid_other,
                "channel": "external_streamer",
                "created_wall_time": 1796410000.0,
                "status": "completed",
                "state": "retry",
                "can_retry": True,
                "segments": [],
            },
        ]
        presented = [present_session(item) for item in raw_sessions]
        launcher._set_sessions(presented, "")

        prev_rec = RecordingState(sid_alice, self.out_dir, "incomplete", has_media=True)
        prev_rec.active = False
        launcher._records["alice"] = prev_rec

        callbacks = {}
        def fake_spawn(command, env, on_lines, on_exit, *, show_window=False):
            callbacks[command[-1]] = (on_lines, on_exit)

        with patch.object(launcher, "_spawn", side_effect=fake_spawn), \
             patch.object(launcher, "_send_notification"):
            launcher.processSession(sid_alice)
            launcher.processSession(sid_other)

            self.assertEqual(len(launcher.activeRecoveries), 2)
            alice_row = self._channel_row(launcher, "alice")
            self.assertTrue(alice_row["recovering"])
            self.assertFalse(alice_row["active"])
            self.assertEqual(alice_row["badge"], tr("Подготовка"))
            self.assertEqual(launcher.model._rows[0]["login"], "alice")

            on_lines, on_exit = callbacks[sid_alice]
            on_lines([
                "[CHAT_PART] part=1 total=2 file=alice_part1.mp4",
                "[1/2] Chat render: [====----------------]  14%",
            ])
            launcher._drain()

            self.assertEqual(self._channel_row(launcher, "alice")["badge"], tr("Рендер чата"))
            self.assertEqual(self._channel_row(launcher, "alice")["progress"], 14.0)
            self.assertEqual(self._channel_row(launcher, "alice")["progressText"], "14.0%")
            sess_row = launcher._session_by_id(sid_alice)
            self.assertEqual(sess_row["progress"], 14.0)
            self.assertEqual(sess_row["partLabel"], tr("Часть {0} из {1}").format(1, 2))

            live_state = RecordingState("9" * 32, self.out_dir, "recording", has_media=True)
            live_state.progress = -1.0
            launcher._record_jobs["alice"] = live_state
            launcher._records["alice"] = live_state
            launcher._publish_channels()
            live_card = self._channel_row(launcher, "alice")
            self.assertTrue(live_card["active"])
            self.assertFalse(live_card["recovering"])
            self.assertTrue(any(item["session_id"] == sid_alice for item in launcher.activeRecoveries))

            launcher._record_jobs.pop("alice")
            launcher._records["alice"] = prev_rec

            legacy_sid = "e" * 32
            launcher._recovery_jobs[legacy_sid] = True
            launcher._publish_recoveries()
            self.assertEqual(len(launcher.activeRecoveries), 3)
            self.assertTrue(any(item["session_id"] == legacy_sid and item["stageLabel"] == tr("Обработка")
                                for item in launcher.activeRecoveries))
            launcher._recovery_jobs.pop(legacy_sid)

            with patch.object(launcher, "refreshSessions") as refresh:
                on_exit(0)
                refresh.assert_called_once()
            self.assertEqual(prev_rec.stage, "ended")
            self.assertEqual(prev_rec.detail, tr("Повторная обработка завершена"))
            self.assertEqual([item["session_id"] for item in launcher.activeRecoveries], [sid_other])
            self.assertFalse(self._channel_row(launcher, "alice")["recovering"])

    def test_qml_displays_recovery_progress_inside_sessions_dialog_and_after_closing(self):
        launcher = self._make_launcher()
        sid = "a" * 32
        session_snapshot = [{
            "session_id": sid,
            "channel": "alice",
            "created_wall_time": 1796411787.0,
            "ended_wall_time": 1796419720.0,
            "status": "completed",
            "state": "error",
            "can_retry": True,
            "segments": [],
        }]

        source = Path(__file__).resolve().parents[1]
        engine = QQmlApplicationEngine()
        warnings = []
        engine.warnings.connect(lambda entries: warnings.extend(item.toString() for item in entries))
        engine.rootContext().setContextProperty("backend", launcher)
        engine.load(QUrl.fromLocalFile(str(source / "qml" / "Main.qml")))
        self.assertTrue(engine.rootObjects(), warnings)
        window = engine.rootObjects()[0]
        window.resize(780, 720)
        window.show()
        try:
            self.app.processEvents()
            sessions_dialog = window.findChild(QObject, "sessionsDialog")
            self.assertIsNotNone(sessions_dialog)

            callbacks = {}
            def fake_spawn(command, env, on_lines, on_exit, *, show_window=False):
                callbacks[command[-1]] = (on_lines, on_exit)

            with patch.object(qt_launcher.recording_sessions, "list_sessions", return_value=session_snapshot), \
                 patch.object(launcher, "_spawn", side_effect=fake_spawn), \
                 patch.object(launcher, "_send_notification"):
                self.assertTrue(QMetaObject.invokeMethod(sessions_dialog, "open"))
                self.assertTrue(_wait_until(lambda: sessions_dialog.property("opened")))
                self.assertTrue(_wait_until(lambda: not launcher.sessionsBusy))
                self.assertTrue(_wait_until(lambda: len(launcher.sessions) == 1))

                launcher.processSession(sid)
                on_lines, on_exit = callbacks[sid]
                on_lines([
                    "[CHAT_PART] part=1 total=2 file=alice_part1.mp4",
                    "[2/2] Compositing: [========------------]  42.3% | 45:10 / 106:42 | 2.4x",
                ])
                launcher._drain()
                self.app.processEvents()

                dialog_content = sessions_dialog.property("contentItem")
                progress_card = _find_visual_item(dialog_content, "sessionRecoveryProgressCard")
                stage_pill = _find_visual_item(dialog_content, "sessionRecoveryStagePill")
                part_label = _find_visual_item(dialog_content, "sessionRecoveryPartLabel")
                detail_label = _find_visual_item(dialog_content, "sessionRecoveryDetailLabel")
                percent_label = _find_visual_item(dialog_content, "sessionRecoveryPercentLabel")
                row_percent_labels = [
                    item for item in _find_visual_items(dialog_content, "sessionRowPercentLabel")
                    if item.isVisible()
                ]

                self.assertIsNotNone(progress_card)
                self.assertTrue(progress_card.isVisible())
                self.assertEqual(stage_pill.property("label"), tr("Сведение"))
                self.assertNotIn("%", stage_pill.property("label"))
                self.assertEqual(part_label.property("text"), tr("Часть {0} из {1}").format(1, 2))
                self.assertTrue(detail_label.isVisible())
                self.assertNotIn("%", detail_label.property("text"))
                self.assertEqual(percent_label.property("text"), "42.3%")
                self.assertTrue(any(item.property("text") == "42.3%" for item in row_percent_labels))

                self.assertTrue(QMetaObject.invokeMethod(sessions_dialog, "close"))
                self.assertTrue(_wait_until(lambda: not sessions_dialog.property("visible")))
                self.app.processEvents()

                active_panel = window.findChild(QObject, "activeRecoveryPanel")
                sessions_dot = window.findChild(QObject, "sessionsActiveDot")
                panel_pill = _find_visual_item(active_panel, "activeRecoveryStagePill")
                panel_detail = _find_visual_item(active_panel, "activeRecoveryDetailLabel")
                panel_percent = _find_visual_item(active_panel, "activeRecoveryPercentLabel")

                self.assertTrue(active_panel.isVisible())
                self.assertTrue(sessions_dot.isVisible())
                self.assertEqual(panel_pill.property("label"), tr("Сведение"))
                self.assertNotIn("%", panel_pill.property("label"))
                self.assertTrue(panel_detail.isVisible())
                self.assertNotIn("%", panel_detail.property("text"))
                self.assertEqual(panel_percent.property("text"), "42.3%")

                channel_list = window.findChild(QObject, "channelList")
                cards = [item for item in channel_list.property("contentItem").childItems()
                         if item.objectName() == "channelCard"]
                alice_card = next(card for card in cards if card.property("entry")["login"] == "alice")
                card_percent = _find_visual_item(alice_card, "channelProgressPercentLabel")
                self.assertIsNotNone(card_percent)
                self.assertTrue(card_percent.isVisible())
                self.assertEqual(card_percent.property("text"), "42.3%")

                active_row = _find_visual_item(active_panel, "activeRecoveryRow")
                click_pos = active_row.mapToScene(QPointF(active_row.width() / 2, active_row.height() / 2)).toPoint()
                QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=click_pos)
                self.assertTrue(_wait_until(lambda: sessions_dialog.property("opened")))
                self.assertEqual(sessions_dialog.property("selectedId"), sid)
                self.assertTrue(QMetaObject.invokeMethod(sessions_dialog, "close"))
                self.assertTrue(_wait_until(lambda: not sessions_dialog.property("visible")))

                window.resize(440, 300)
                self.app.processEvents()
                self.assertLessEqual(active_panel.x() + active_panel.width(), window.width())
                self.assertFalse(panel_detail.isVisible())

                on_exit(0)
                self.assertTrue(_wait_until(lambda: not active_panel.isVisible()))
                self.assertFalse(sessions_dot.isVisible())
                self.assertFalse(warnings, warnings)
        finally:
            window.hide()
            self.app.processEvents()
            del engine


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 Essentials required")
class RecoveryProgressLocalizationTests(unittest.TestCase):
    def test_english_and_russian_recovery_labels_and_qml_compile_cleanly(self):
        script = """
import json
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QMetaObject, QObject, QUrl
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import stream_chat_recorder_gui as gui_entry
from lib import qt_launcher
from lib.i18n import install_qml_translation, tr, ui_language
from lib.launcher_recording import RecoveryState
from lib.session_recovery_gui import apply_recovery_progress, present_session

lang = ui_language()
app = QApplication(["SCR recovery locale test"])
install_qml_translation(app)

job = RecoveryState(session_id="a" * 32, channel="alice", display_channel="Alice")
job.consume("[CHAT_PART] part=1 total=2 file=alice_part1.mp4")
job.consume("[2/2] Compositing: [========------------]  42.3% | 45:10 / 106:42 | 2.4x")
snap = job.snapshot()

if lang == "en":
    assert snap["stageLabel"] == "Compositing", snap
    assert snap["partLabel"] == "Part 1 of 2", snap
    assert snap["stageDetail"] == "Part 1 of 2 · Stage 2 of 2 · 45:10 / 106:42 · 2.4x", snap
    assert tr("Повторная обработка · {0}").format(snap["stageDetail"]).startswith("Reprocessing · ")
else:
    assert snap["stageLabel"] == "Сведение", snap
    assert snap["partLabel"] == "Часть 1 из 2", snap
    assert snap["stageDetail"] == "Часть 1 из 2 · Этап 2 из 2 · 45:10 / 106:42 · 2.4x", snap

overlaid = apply_recovery_progress(present_session({
    "session_id": "a" * 32, "channel": "alice", "state": "retry", "can_retry": True, "segments": [],
}), snap)
expected_status = "Status  Compositing" if lang == "en" else "Состояние  Сведение"
assert expected_status in overlaid["details"], overlaid["details"]

root = Path(qt_launcher.os.environ["STREAMCHATRECORDER_DATA_DIR"]).parent
data_dir = root / "profile"
data_dir.mkdir(exist_ok=True)
hist = data_dir / "config" / "streamers_history.json"
hist.parent.mkdir(parents=True, exist_ok=True)
hist.write_text(json.dumps([{"login": "alice", "display_name": "Alice"}]), encoding="utf-8")
pos = data_dir / "config" / "chat_positions.json"
pos.write_text("{}", encoding="utf-8")

with (
    patch.object(qt_launcher.channels, "get_history_file", return_value=str(hist)),
    patch.object(qt_launcher.channels, "get_cached_avatar_path", return_value=str(root / "none.png")),
    patch.object(qt_launcher.windows_startup, "is_autostart_enabled", return_value=False),
    patch.object(gui_entry, "get_gui_config_path", return_value=str(data_dir / "config" / "gui.json")),
    patch("lib.chat_position_gui.get_positions_config_path", return_value=str(pos)),
    patch.object(qt_launcher, "automatic_tools_enabled", return_value=False),
    patch.object(qt_launcher, "find_external_tool", return_value="tool.exe"),
    patch.object(qt_launcher, "WindowsTray"),
):
    launcher = qt_launcher.Launcher(Path.cwd(), auto_refresh=False)
    launcher._session_rows = [present_session({
        "session_id": "a" * 32, "channel": "alice", "state": "error", "can_retry": True, "segments": [],
    })]
    with patch.object(launcher, "_spawn") as spawn:
        launcher.processSession("a" * 32)
        spawn.assert_called_once()
        launcher._update_recovery("a" * 32, launcher._recovery_jobs["a" * 32], [
            "[CHAT_PART] part=1 total=2 file=alice_part1.mp4",
            "[2/2] Compositing: [========------------]  42.3% | 45:10 / 106:42 | 2.4x",
        ])
        launcher._drain()

    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda entries: warnings.extend(item.toString() for item in entries))
    engine.rootContext().setContextProperty("backend", launcher)
    engine.load(QUrl.fromLocalFile(str(Path.cwd() / "qml" / "Main.qml")))
    assert engine.rootObjects(), warnings
    win = engine.rootObjects()[0]
    win.show()
    QTest.qWait(50)
    def find_visual(item, name):
        if item is None:
            return None
        if item.objectName() == name:
            return item
        for child in item.childItems():
            found = find_visual(child, name)
            if found is not None:
                return found
        return None

    try:
        panel = find_visual(win.contentItem(), "activeRecoveryPanel")
        assert panel is not None and panel.isVisible()
        pill = find_visual(panel, "activeRecoveryStagePill")
        pct = find_visual(panel, "activeRecoveryPercentLabel")
        detail = find_visual(panel, "activeRecoveryDetailLabel")
        assert pill is not None and pill.property("label") == ("Compositing" if lang == "en" else "Сведение")
        assert pct is not None and pct.property("text") == "42.3%"
        assert detail is not None and "Part 1 of 2" in detail.property("text") if lang == "en" else "Часть 1 из 2" in detail.property("text")
        assert not warnings, warnings
    finally:
        win.hide()
        app.processEvents()
        del engine
        launcher._event_timer.stop()
        launcher._status_timer.stop()
        launcher._session_timer.stop()
        launcher._pool.shutdown()
        launcher._tray_pool.shutdown()
"""
        project = Path(__file__).resolve().parents[1]
        for locale in ("en_US", "ru_RU"):
            with self.subTest(locale=locale), tempfile.TemporaryDirectory() as directory:
                env = dict(
                    os.environ,
                    QT_QPA_PLATFORM="offscreen",
                    QT_QUICK_BACKEND="software",
                    STREAMCHATRECORDER_LOCALE=locale,
                    STREAMCHATRECORDER_DATA_DIR=str(Path(directory) / "profile"),
                    STREAMCHATRECORDER_DOWNLOAD_DIR=str(Path(directory) / "downloads"),
                )
                subprocess.run(
                    [sys.executable, "-X", "utf8", "-c", script],
                    cwd=project,
                    env=env,
                    check=True,
                    timeout=25,
                )


if __name__ == "__main__":
    unittest.main()
