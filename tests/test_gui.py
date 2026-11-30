"""Launcher behavior with Qt's offscreen platform and isolated dependencies."""

from contextlib import ExitStack
from datetime import datetime
import io
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

import stream_chat_recorder_gui as entry
from lib import twitch_user_service
from lib.app_version import DISPLAY_VERSION
from lib.launcher_recording import RecordingState
from lib.recording_session_cleanup import CleanupEntry, CleanupFile, CleanupPlan, CleanupResult

try:
    from PySide6.QtCore import QObject, QRect, QSize, Signal
    from PySide6.QtGui import QWindow
    from PySide6.QtWidgets import QApplication
    from lib import qt_launcher as gui
except ModuleNotFoundError as error:
    if error.name != "PySide6":
        raise
    QApplication = None


class GuiSettingsTests(unittest.TestCase):
    def test_atomic_settings_failure_preserves_previous_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            path.write_text('{"record_chat":true}', encoding="utf-8")
            with patch.object(os, "replace", side_effect=OSError("disk error")):
                with self.assertRaises(OSError):
                    entry._write_settings_json(str(path), {"record_chat": False})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"record_chat": True})
            self.assertEqual(list(Path(tmp).iterdir()), [path])

    def test_saving_recording_preferences_preserves_desktop_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gui_settings.json"
            path.write_text('{"live_notifications":false,"hide_to_tray":false}', encoding="utf-8")
            with patch.object(entry, "get_gui_config_path", return_value=str(path)):
                self.assertFalse(entry.load_gui_settings()["direct_recording"])
                self.assertEqual(entry.load_gui_settings()["recording_quality"], "auto")
                entry.save_gui_settings({"record_chat": False, "direct_recording": True, "recording_quality": "1440"})
                settings = entry.load_gui_settings()
            self.assertFalse(settings["record_chat"])
            self.assertTrue(settings["direct_recording"])
            self.assertEqual(settings["recording_quality"], "1440")
            self.assertFalse(settings["live_notifications"])
            self.assertFalse(settings["hide_to_tray"])

    def test_changelog_loader_and_path_resolution(self):
        self.assertTrue(Path(entry.get_changelog_path()).is_file())
        self.assertIn(f"v{DISPLAY_VERSION}", entry.load_changelog_text())

    @unittest.skipUnless(os.name == "nt", "Windows inherited pipe regression")
    def test_windowed_cli_can_restore_inherited_output_pipes(self):
        result = subprocess.run([
            sys.executable, "-X", "utf8", "-c",
            "import sys, stream_chat_recorder_gui as g; sys.stdout=None; sys.stderr=None; "
            "g._restore_cli_output_streams(); print('stdout-restored', flush=True); "
            "print('stderr-restored', file=sys.stderr, flush=True)"
        ], capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("stdout-restored", result.stdout)
        self.assertIn("stderr-restored", result.stderr)

    @unittest.skipUnless(os.name == "nt", "Windows startup window policy")
    def test_silent_runner_preserves_explicit_show_window(self):
        import stream_chat_recorder  # Registers the Windows subprocess policy.

        with patch.object(subprocess._winapi, "CreateProcess", side_effect=OSError("test only")) as create:
            for show in (True, False):
                info = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=1) if show else None
                with self.assertRaisesRegex(OSError, "test only"):
                    subprocess.Popen([sys.executable, "--version"], startupinfo=info)
                self.assertTrue(create.call_args.args[5] & subprocess.CREATE_NO_WINDOW)
                self.assertEqual(create.call_args.args[8].wShowWindow, 1 if show else subprocess.SW_HIDE)

    def test_partial_twitch_response_does_not_claim_failed_stream_is_offline(self):
        response = {"data": {"users": [
            {"login": "alice", "stream": None},
            {"login": "bob", "stream": {"id": "111"}},
            {"login": "charlie"},
        ]}, "errors": [{"path": ["users", 0, "stream"]}]}
        open_url = MagicMock()
        reply = open_url.return_value.__enter__.return_value
        with patch.object(twitch_user_service.urllib.request, "urlopen", open_url):
            reply.read.return_value = json.dumps(response).encode()
            info = twitch_user_service.fetch_twitch_streamers_info(["alice", "bob", "charlie"])
            self.assertNotIn("alice", info)
            self.assertNotIn("charlie", info)
            self.assertEqual(info["bob"]["stream_id"], "111")
            del response["errors"]
            reply.read.return_value = json.dumps(response).encode()
            info = twitch_user_service.fetch_twitch_streamers_info(["alice", "bob", "charlie"])
            self.assertIs(info["alice"]["is_live"], False)

    @unittest.skipUnless(sys.platform == "win32", "Windows certificate validation")
    def test_twitch_metadata_requests_use_windows_certificate_validation(self):
        import truststore

        with patch.object(twitch_user_service.urllib.request, "urlopen") as open_url:
            open_url.return_value.__enter__.return_value.read.return_value = b'{"data":{"users":[]}}'
            twitch_user_service.fetch_twitch_streamers_info(["alice"])
            status_context = open_url.call_args.kwargs["context"]

        with patch.object(twitch_user_service.urllib.request, "build_opener") as build_opener:
            response = build_opener.return_value.open.return_value.__enter__.return_value
            response.geturl.return_value = "https://cdn.example.com/avatar.png"
            response.headers = {}
            response.read.return_value = b""
            twitch_user_service._download_avatar_bytes(response.geturl.return_value)
            redirect_handler, https_handler = build_opener.call_args.args

        self.assertIsInstance(redirect_handler, twitch_user_service._HttpsOnlyRedirectHandler)
        for context in (status_context, https_handler._context):
            self.assertIsInstance(context, truststore.SSLContext)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)


@unittest.skipIf(QApplication is None, "PySide6 Essentials required")
class QtLauncherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication(["VodRecovery test"])

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.directory = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.object(gui, "get_default_directory", return_value=str(self.directory)))
        self.stack.enter_context(patch.object(gui, "load_gui_settings", return_value={
            "hide_to_tray": True, "from_start": True, "record_chat": True,
            "live_notifications": True, "live_sound": False,
        }))
        self.stack.enter_context(patch.object(gui, "save_gui_settings"))
        self.stack.enter_context(patch.object(gui.windows_startup, "is_autostart_enabled", return_value=False))
        self.stack.enter_context(patch.object(gui.channels, "ensure_dirs"))
        self.stack.enter_context(patch.object(gui.channels, "get_history_file", return_value=str(self.directory / "streamers_history.json")))
        self.stack.enter_context(patch.object(gui.channels, "load_streamer_history", return_value=[
            {"login": "alice"}, {"login": "bob"},
        ]))
        self.stack.enter_context(patch.object(gui.channels, "get_cached_avatar_path", return_value=str(self.directory / "none.png")))
        self.launcher = gui.Launcher(self.directory, auto_refresh=False)
        self.addCleanup(self.launcher._event_timer.stop)
        self.addCleanup(self.launcher._status_timer.stop)
        self.addCleanup(self.launcher._session_timer.stop)
        self.addCleanup(self.launcher._pool.shutdown)
        self.addCleanup(self.launcher._tray_pool.shutdown)

    def model_row(self, row=0):
        return self.launcher.model.data(self.launcher.model.index(row, 0), self.launcher.model.Entry)

    def test_pipe_reader_preserves_carriage_return_and_split_utf8(self):
        class SplitPipe(io.BytesIO):
            def read1(self, _size):
                return self.read(2)

        content = SplitPipe("запись\rframe=1\r\nпоследняя".encode())
        self.assertEqual([line for batch in gui._pipe_batches(content) for line in batch],
                         ["запись", "frame=1", "последняя"])

    def test_late_callbacks_cannot_replace_new_recording(self):
        old = RecordingState("a"*32, self.directory, "checking")
        state = RecordingState("b"*32, self.directory, "waiting")
        self.launcher._record_jobs["alice"] = state
        self.launcher._records["alice"] = state
        self.launcher._update_recording("alice", old, ["ERROR: failed"])
        self.launcher._finish_recording("alice", old, 1)
        self.assertIs(self.launcher._record_jobs["alice"], state)
        self.assertFalse(state.log)

    def test_failed_recording_still_exposes_log(self):
        state = RecordingState("a"*32, self.directory, "checking")
        self.launcher._record_jobs["alice"] = state
        self.launcher._records["alice"] = state
        self.launcher._post(self.launcher._update_recording, "alice", state, ["ERROR: failed"])
        self.launcher._post(self.launcher._finish_recording, "alice", state, 7)
        self.assertFalse(self.model_row()["hasLog"])
        self.launcher._drain()
        self.assertTrue(self.model_row()["hasLog"])
        self.assertIn("Код выхода 7", self.model_row()["detail"])
        self.launcher.showLog("alice")
        self.assertIn("ERROR: failed", self.launcher.logText)

    def test_channel_model_patches_a_row_without_reset(self):
        reset = Mock()
        changed = Mock()
        self.launcher.model.modelReset.connect(reset)
        self.launcher.model.dataChanged.connect(changed)
        self.launcher._info["alice"] = {"is_live": True, "viewers": 9}
        self.launcher._publish_channels()
        reset.assert_not_called()
        changed.assert_called_once()
        self.assertEqual(self.model_row()["viewers"], 9)

    def test_failed_live_status_refresh_ends_check_and_reports_error(self):
        with (
            patch.object(self.launcher._pool, "submit"),
            patch.object(twitch_user_service.urllib.request, "urlopen", side_effect=TimeoutError("network timed out")),
        ):
            self.launcher.refresh()
            self.assertEqual(self.launcher.summary, "Проверяем статусы")
            self.launcher._fetch_channels(("alice", "bob"))
            self.launcher._drain()
        self.assertFalse(self.launcher.refreshing)
        self.assertEqual(self.launcher.summary, "Не удалось обновить статусы")
        self.assertIn("network timed out", self.launcher.notice)
        self.assertEqual(self.model_row()["badge"], "Статус неизвестен")
        self.assertFalse(self.model_row()["isOffline"])

        self.launcher._apply_refresh({"alice": {"is_live": True}, "bob": {"is_live": False}}, {}, "")
        self.assertEqual(self.launcher.summary, "В эфире 1 из 2")
        self.assertTrue(self.model_row()["isLive"])

    def test_start_keeps_recorder_options_and_unique_uuid(self):
        self.assertNotIn("from_start", self.launcher.settings)
        self.launcher._settings["record_chat"] = False
        proxy = "http://proxy.example:2080"
        with patch.object(self.launcher, "_spawn") as spawn, patch.object(gui.channels, "add_or_bump_streamer"), \
             patch.dict(os.environ, {"HTTPS_PROXY": proxy}):
            self.launcher.startRecording("alice", True)
            self.launcher.startRecording("alice", True)
            spawn.assert_called_once()
        command, environment, *_ = spawn.call_args.args
        for item in ("--record", "alice", "--wait", "--skip-chat-gui", "--record-session-id"):
            self.assertIn(item, command)
        self.assertNotIn("--from-start", command)
        self.assertNotIn("--record-direct", command)
        self.assertEqual(command[command.index("--record-session-id") + 1], self.launcher._record_jobs["alice"].session_id)
        self.assertEqual(environment["STREAMCHATRECORDER_RECORD_CHAT"], "0")
        self.assertEqual(environment["HTTPS_PROXY"], proxy)

    def test_direct_route_is_selected_for_new_sessions(self):
        with patch.object(self.launcher, "_spawn") as spawn:
            self.launcher.startRecording("alice", False)
            self.launcher.setPreference("direct_recording", True)
            self.launcher.startRecording("bob", True)

        self.assertTrue(self.launcher.settings["direct_recording"])
        gui.save_gui_settings.assert_called_once_with({"direct_recording": True})
        first, second = (call.args[0] for call in spawn.call_args_list)
        self.assertNotIn("--record-direct", first)
        self.assertIn("--record-direct", second)
        self.assertIn("--wait", second)

    def test_recording_quality_is_saved_and_used_for_new_sessions(self):
        self.assertEqual(self.launcher.settings["recording_quality"], "auto")
        with patch.object(self.launcher, "_spawn") as spawn:
            self.launcher.startRecording("alice", False)
            self.launcher.setRecordingQuality("1440")
            self.launcher.setRecordingQuality("unsupported")
            self.launcher.startRecording("bob", True)

        self.assertEqual(self.launcher.settings["recording_quality"], "1440")
        gui.save_gui_settings.assert_called_once_with({"recording_quality": "1440"})
        first, second = (call.args[0] for call in spawn.call_args_list)
        self.assertNotIn("--record-quality", first)
        self.assertEqual(second[second.index("--record-quality") + 1], "1440")
        self.assertIn("--wait", second)

    def test_stop_flag_uses_uuid_and_spares_finalization(self):
        waiting = RecordingState("a"*32, self.directory, "waiting")
        finalizing = RecordingState("b"*32, self.directory, "compositing")
        self.launcher._record_jobs.update(alice=waiting, bob=finalizing)
        with patch.object(tempfile, "gettempdir", return_value=str(self.directory)):
            self.launcher.stopRecording("alice")
            self.launcher.stopRecording("bob")
        self.assertEqual(sorted(item.name for item in self.directory.iterdir()), [f"stop_{waiting.session_id}.flag"])
        self.assertEqual(waiting.stage, "stopping")
        self.assertEqual(finalizing.stage, "compositing")

    def test_close_hides_to_tray_without_stopping_capture(self):
        self.launcher._record_jobs["alice"] = RecordingState("a"*32, self.directory, "waiting")
        with patch.object(self.launcher, "requestTray") as tray, patch.object(self.launcher, "stopRecording") as stop:
            self.launcher.requestClose()
            tray.assert_called_once()
            stop.assert_not_called()

    def test_explicit_exit_waits_for_recovery(self):
        self.launcher._recovery_jobs["a"*32] = True
        close = Mock()
        self.launcher.allowClose.connect(close)
        self.launcher.confirmExit()
        close.assert_not_called()
        self.assertTrue(self.launcher._closing)

    def test_visual_notification_with_sound_disabled(self):
        with patch.object(self.launcher._tray, "notify") as notify:
            self.launcher.testNotification()
            self.launcher._tray_pool.submit(lambda: None).result(timeout=3)
            notify.assert_called_once()

    def test_recovery_launch_uses_selected_uuid_and_blocks_duplicate(self):
        ids = ["a"*32, "b"*32]
        self.launcher._session_rows = [{"session_id": item, "channel": "alice", "can_retry": True} for item in ids]
        with patch.object(self.launcher, "_spawn") as spawn:
            self.launcher.processSession(ids[1])
            self.launcher.processSession(ids[1])
            spawn.assert_called_once()
        self.assertEqual(spawn.call_args.args[0][-2:], ["--process-session-id", ids[1]])
        self.assertTrue(self.launcher._session_by_id(ids[0])["can_retry"])
        self.assertFalse(self.launcher._session_by_id(ids[1])["can_retry"])

    def test_session_cleanup_requires_matching_preview_and_rechecks_busy_sessions(self):
        selected, waiting, processing = (letter * 32 for letter in "abc")
        self.launcher._session_rows = [{"session_id": selected, "channel": "alice", "can_retry": True}]
        self.launcher._record_jobs["bob"] = RecordingState(waiting, self.directory, "waiting")
        media = str(self.directory / f"alice [{selected}].mp4")
        cleanup_plan = CleanupPlan(self.directory, True, (
            CleanupEntry(selected, (CleanupFile(media, "recording", 17, ()),)),
        ), ((waiting, "Сессия активна."),))
        result = CleanupResult((selected,), (media,), cleanup_plan.skipped)
        with (
            patch.object(self.launcher._pool, "submit", side_effect=lambda worker, *args: worker(*args)),
            patch.object(gui, "plan_session_cleanup", return_value=cleanup_plan) as prepare,
            patch.object(gui, "execute_session_cleanup", return_value=result) as execute,
            patch.object(self.launcher, "refreshSessions") as refresh,
        ):
            self.launcher.requestSessionCleanup(selected, True)
            self.launcher._drain()
            prepare.assert_called_once_with((selected,), include_files=True, busy_ids={waiting})
            preview = self.launcher.sessionCleanupPreview
            self.assertEqual(preview["files"], [media])
            self.assertEqual(preview["skipped"], 1)
            self.assertFalse(preview["all"])
            self.launcher.confirmSessionCleanup("wrong-token")
            self.launcher.cancelSessionCleanup("wrong-token")
            execute.assert_not_called()

            self.launcher._recovery_jobs[processing] = True
            self.launcher.confirmSessionCleanup(preview["token"])
            self.assertTrue(self.launcher.sessionCleanupBusy)
            self.assertEqual(self.launcher.sessionCleanupPreview, {})
            self.launcher.confirmSessionCleanup(preview["token"])
            self.launcher._drain()
            execute.assert_called_once_with(cleanup_plan, gui._move_session_file_to_trash,
                                            busy_ids={waiting, processing})
            refresh.assert_called_once_with()
            self.assertIn("Файлов записи и чата в корзине: 1", self.launcher.notice)

    def test_session_cleanup_all_is_unfiltered_and_closing_invalidates_confirmation(self):
        selected = "a" * 32
        cleanup_plan = CleanupPlan(self.directory, False, (CleanupEntry(selected, ()),), ())
        with (
            patch.object(self.launcher._pool, "submit", side_effect=lambda worker, *args: worker(*args)),
            patch.object(gui, "plan_session_cleanup", return_value=cleanup_plan) as prepare,
            patch.object(gui, "execute_session_cleanup") as execute,
        ):
            self.launcher.requestSessionCleanup("", False)
            self.launcher._drain()
            prepare.assert_called_once_with(None, include_files=False, busy_ids=set())
            preview = self.launcher.sessionCleanupPreview
            self.assertTrue(preview["all"])
            self.assertFalse(preview["includeFiles"])
            self.launcher.setSessionsVisible(False)
            self.launcher.confirmSessionCleanup(preview["token"])
            self.assertEqual(self.launcher.sessionCleanupPreview, {})
            execute.assert_not_called()

    def test_chat_editor_requests_visible_window(self):
        with patch.object(self.launcher, "_spawn") as spawn:
            self.launcher.openChatEditor("alice")
        self.assertEqual(spawn.call_args.args[0][-2:], ["--chat-gui", "alice"])
        self.assertIs(spawn.call_args.kwargs["show_window"], True)

    def test_format_last_recorded_relative_days(self):
        now = datetime(2026, 11, 12, 20, 0, 0)
        self.assertEqual(gui._format_last_recorded("2026-11-12 19:00:11", now=now), "Последняя запись · сегодня в 19:00")
        self.assertEqual(gui._format_last_recorded("2026-11-11 08:15:00", now=now), "Последняя запись · вчера в 08:15")
        self.assertEqual(gui._format_last_recorded("2026-11-10 23:45:59", now=now), "Последняя запись · позавчера в 23:45")
        self.assertEqual(gui._format_last_recorded("2026-11-05 14:20:00", now=now), "Последняя запись · 05.11.2026 в 14:20")
        self.assertEqual(gui._format_last_recorded("", now=now), "")
        self.assertEqual(gui._format_last_recorded("manual note", now=now), "manual note")

    def test_publish_channels_formats_last_recorded_relatively(self):
        self.launcher._history = {"alice": {"login": "alice", "last_recorded": datetime.now().strftime("%Y-%m-%d 12:34:56")}}
        self.launcher._publish_channels()
        row = self.launcher.model._rows[0]
        self.assertEqual(row["detail"], "Последняя запись · сегодня в 12:34")

    def test_plan_log_sync_incremental_and_reset(self):
        self.assertEqual(gui._plan_log_sync(["a", "b"], ["a", "b", "c"]), ("patch", 0))
        self.assertEqual(gui._plan_log_sync(["a", "progress 10%"], ["a", "progress 25%"]), ("patch", 0))
        self.assertEqual(gui._plan_log_sync(["0", "1", "2", "3"], ["2", "3", "4"]), ("patch", 2))
        self.assertEqual(gui._plan_log_sync(["a", "b"], []), ("reset", 0))
        self.assertEqual(gui._plan_log_sync([], ["a"]), ("reset", 0))
        self.assertEqual(gui._plan_log_sync(["a", "b", "c"], ["x", "y", "z"]), ("reset", 0))

    def test_waiting_or_adding_channel_does_not_mark_last_recorded(self):
        self.launcher._history["alice"] = {"login": "alice", "last_recorded": "2026-11-11 20:00:00"}
        with patch.object(gui.channels, "add_or_bump_streamer") as bump, patch.object(self.launcher, "_spawn"):
            self.launcher.addChannel("charlie")
            bump.assert_called_once_with("charlie")
            bump.reset_mock()

            self.launcher.startRecording("alice", True)
            state = self.launcher._record_jobs["alice"]
            self.launcher._update_recording("alice", state, [
                "[LIFECYCLE] state=waiting reason=offline part=1 attempt=1 has_media=0",
            ])
            self.launcher._finish_recording("alice", state, 0)
            bump.assert_not_called()

    def test_actual_media_marks_last_recorded(self):
        with patch.object(gui.channels, "add_or_bump_streamer") as bump, patch.object(self.launcher, "_spawn"):
            self.launcher.startRecording("alice", True)
            state = self.launcher._record_jobs["alice"]
            self.launcher._update_recording("alice", state, [
                "[LIFECYCLE] state=waiting reason=offline part=1 attempt=1 has_media=0",
            ])
            bump.assert_not_called()
            self.launcher._update_recording("alice", state, [
                "[LIFECYCLE] state=recording reason=media part=1 attempt=1 has_media=1",
            ])
            bump.assert_called_once_with("alice", mark_recorded=True)
            bump.reset_mock()
            self.launcher._finish_recording("alice", state, 0)
            bump.assert_called_once_with("alice", mark_recorded=True)

    def test_twitch_user_service_preserves_last_recorded_unless_marked(self):
        with tempfile.TemporaryDirectory() as tmp:
            history_file = Path(tmp) / "streamers_history.json"
            history_file.write_text(
                json.dumps([{"login": "alice", "display_name": "alice", "last_recorded": "2026-11-11 20:00:00"}]),
                encoding="utf-8",
            )
            # Load real unpatched functions to exercise streamers_history.json directly.
            ns_file = Path(__file__).resolve().parents[1] / "lib" / "twitch_user_service.py"
            with patch.object(twitch_user_service, "ensure_dirs"), \
                 patch.object(twitch_user_service, "get_history_file", return_value=str(history_file)), \
                 patch.object(twitch_user_service, "load_streamer_history", wraps=lambda: json.loads(history_file.read_text(encoding="utf-8"))):
                added = twitch_user_service.add_or_bump_streamer("charlie")
                self.assertEqual(added["last_recorded"], "")
                bumped = twitch_user_service.add_or_bump_streamer("alice")
                self.assertEqual(bumped["last_recorded"], "2026-11-11 20:00:00")
                recorded = twitch_user_service.add_or_bump_streamer("alice", mark_recorded=True)
                self.assertRegex(recorded["last_recorded"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
                self.assertTrue(ns_file.is_file())

    def test_window_size_defaults_clamping_and_save(self):
        self.assertEqual((self.launcher.windowWidth, self.launcher.windowHeight), (762, 730))
        self.assertNotIn("window_width", self.launcher._settings)
        for value in ("1e999", "-1e999"):
            self.assertEqual(gui._coerce_window_dimension(value, 680, 762), 762)

        with patch.object(gui, "load_gui_settings", return_value={
            "record_chat": True, "live_notifications": True,
            "live_sound": True, "hide_to_tray": True, "window_width": 500, "window_height": "780",
        }):
            custom = gui.Launcher(self.directory, auto_refresh=False)
            self.addCleanup(custom._event_timer.stop)
            self.addCleanup(custom._status_timer.stop)
            self.addCleanup(custom._session_timer.stop)
            self.addCleanup(custom._pool.shutdown)
            self.addCleanup(custom._tray_pool.shutdown)
            self.assertEqual((custom.windowWidth, custom.windowHeight), (500, 780))

        with patch.object(gui, "save_gui_settings") as save_mock:
            self.launcher.saveWindowSize(762, 730)
            save_mock.assert_not_called()
            self.launcher.saveWindowSize(790, 620)
            save_mock.assert_called_once_with({"window_width": 790, "window_height": 620})
            self.assertEqual((self.launcher.windowWidth, self.launcher.windowHeight), (790, 620))

    def test_work_area_shrinks_window_and_keeps_saved_size(self):
        class Screen(QObject):
            availableGeometryChanged = Signal(QRect)

            def availableGeometry(self):
                return self.bounds

        window = QWindow()
        window.setGeometry(44, 64, 762, 730)
        window.show()
        self.addCleanup(window.close)
        screen = Screen()
        screen.bounds = QRect(30, 38, 620, 400)
        fit = gui.WorkAreaFit(window, QSize(gui.MIN_WINDOW_WIDTH, gui.MIN_WINDOW_HEIGHT))
        fit._watch_screen(screen)
        self.launcher._window_fit = fit
        self.qt.processEvents()
        self.assertTrue(screen.bounds.contains(window.frameGeometry()), window.frameGeometry())
        self.launcher.saveWindowSize(window.width(), window.height())
        gui.save_gui_settings.assert_not_called()

        screen.bounds = QRect(30, 38, 430, 300)
        screen.availableGeometryChanged.emit(screen.bounds)
        self.qt.processEvents()
        self.assertTrue(screen.bounds.contains(window.frameGeometry()), window.frameGeometry())
        self.assertLess(window.minimumWidth(), gui.MIN_WINDOW_WIDTH)
