"""Regression tests for CLI output stream restoration, broken pipes, and parent exit."""

import errno
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import stream_chat_recorder as core
from lib.cli_output import ParentProcessMonitor, PipeSafeTextStream
from stream_chat_recorder_gui import _restore_cli_output_streams


class _RaisingPipeStream(io.StringIO):
    def __init__(self, exc_factory):
        super().__init__()
        self._exc_factory = exc_factory

    def write(self, data):
        raise self._exc_factory()

    def flush(self):
        raise self._exc_factory()


class _FakeDownloader:
    def __init__(self, *, returncode=None, output=""):
        self.returncode = returncode
        self.stdout = io.StringIO(output)
        self.pid = 999999
        self.stopped = threading.Event()
        self.terminate_count = 0

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminate_count += 1
        self.stopped.set()
        if self.returncode is None:
            self.returncode = 1

    def kill(self):
        self.terminate()

    def wait(self, timeout=None):
        if self.returncode is None:
            if not self.stopped.wait(timeout):
                raise core.subprocess.TimeoutExpired("fake-downloader", timeout)
            if self.returncode is None:
                self.returncode = 1
        return self.returncode


class CLIOutputTests(unittest.TestCase):
    def test_existing_legacy_encoded_pipes_are_reconfigured(self):
        payload = "\u26a0 \u0427\u0430\u0442"
        stdout_content = io.BytesIO()
        stderr_content = io.BytesIO()
        with (
            io.TextIOWrapper(stdout_content, encoding="cp1251") as stdout,
            io.TextIOWrapper(stderr_content, encoding="cp1251") as stderr,
            patch.object(sys, "stdout", stdout),
            patch.object(sys, "stderr", stderr),
        ):
            _restore_cli_output_streams()
            print(payload)
            print(payload, file=sys.stderr)
            self.assertEqual(stdout_content.getvalue(), (payload + os.linesep).encode("utf-8"))
            self.assertEqual(stderr_content.getvalue(), (payload + os.linesep).encode("utf-8"))

    def test_pipe_safe_stream_swallows_broken_pipe_errors_and_keeps_other_oserror(self):
        for factory in (
            lambda: OSError(errno.EINVAL, "Invalid argument"),
            lambda: BrokenPipeError(errno.EPIPE, "Broken pipe"),
            lambda: OSError(0, "No data", None, 232),
        ):
            with self.subTest(factory=factory):
                wrapper = PipeSafeTextStream(_RaisingPipeStream(factory))
                self.assertFalse(wrapper.pipe_broken)
                self.assertEqual(wrapper.write("hello"), 5)
                self.assertTrue(wrapper.pipe_broken)
                wrapper.flush()
                wrapper.writelines(["a", "b"])
                self.assertEqual(wrapper.write("more"), 4)
                wrapper.close()

        disk_full = PipeSafeTextStream(_RaisingPipeStream(lambda: OSError(errno.ENOSPC, "No space left")))
        with self.assertRaises(OSError) as ctx:
            disk_full.write("data")
        self.assertEqual(ctx.exception.errno, errno.ENOSPC)
        self.assertFalse(disk_full.pipe_broken)

    @unittest.skipUnless(os.name == "nt", "Windows detached pipe regression")
    def test_subprocess_survives_parent_closing_pipes_on_task_kill(self):
        with tempfile.TemporaryDirectory() as tmp:
            go_flag = Path(tmp) / "go.flag"
            child_code = (
                "import sys, time\n"
                "from pathlib import Path\n"
                "import stream_chat_recorder as core\n"
                "from stream_chat_recorder_gui import _restore_cli_output_streams\n"
                "print('READY', flush=True)\n"
                "flag = Path(sys.argv[1])\n"
                "deadline = time.monotonic() + 5\n"
                "while not flag.is_file() and time.monotonic() < deadline:\n"
                "    time.sleep(0.02)\n"
                "sys.stdout = None\n"
                "sys.stderr = None\n"
                "_restore_cli_output_streams()\n"
                "core.emit_recording_lifecycle('waiting', 'offline', part=1, attempt=1, has_media=False)\n"
                "print('line after parent pipe closed', flush=True)\n"
                "print('err after parent pipe closed', file=sys.stderr, flush=True)\n"
            )
            proc = subprocess.Popen(
                [sys.executable, "-X", "utf8", "-c", child_code, str(go_flag)],
                cwd=str(Path(__file__).resolve().parents[1]),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
            try:
                ready = proc.stdout.readline().strip()
                self.assertEqual(ready, "READY")
                proc.stdout.close()
                proc.stderr.close()
                go_flag.write_text("1", encoding="ascii")
                self.assertEqual(proc.wait(timeout=10), 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
                if proc.stdout and not proc.stdout.closed:
                    proc.stdout.close()
                if proc.stderr and not proc.stderr.closed:
                    proc.stderr.close()

    def test_parent_process_monitor_tracks_parent_lifecycle_without_leaks(self):
        with ParentProcessMonitor.from_env("STREAMCHATRECORDER_NONEXISTENT_PARENT") as inactive:
            self.assertFalse(inactive.active)
            self.assertFalse(inactive.exited())

        with tempfile.TemporaryDirectory() as tmp:
            stop_file = Path(tmp) / "exit.flag"
            helper = subprocess.Popen(
                [sys.executable, "-c",
                 "import sys, time; from pathlib import Path\n"
                 "p = Path(sys.argv[1])\n"
                 "d = time.monotonic() + 5\n"
                 "while not p.is_file() and time.monotonic() < d: time.sleep(0.02)",
                 str(stop_file)],
            )
            try:
                with patch.dict(os.environ, {"STREAMCHATRECORDER_PARENT_PID": str(helper.pid)}):
                    with ParentProcessMonitor.from_env("STREAMCHATRECORDER_PARENT_PID") as monitor:
                        self.assertTrue(monitor.active)
                        self.assertFalse(monitor.exited())
                        stop_file.write_text("1", encoding="ascii")
                        helper.wait(timeout=5)
                        deadline = time.monotonic() + 2
                        while not monitor.exited() and time.monotonic() < deadline:
                            time.sleep(0.01)
                        self.assertTrue(monitor.exited())
            finally:
                if helper.poll() is None:
                    helper.kill()
                    helper.wait(timeout=5)

    def test_wait_mode_exits_without_retry_when_parent_dies_and_pipe_breaks(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            output = directory / "record.mp4"
            with subprocess.Popen([sys.executable, "-c", "pass"]) as helper:
                helper.wait(timeout=5)
                parent_pid = helper.pid

            broken_out = PipeSafeTextStream(_RaisingPipeStream(lambda: OSError(errno.EINVAL, "Invalid argument")))
            broken_err = PipeSafeTextStream(_RaisingPipeStream(lambda: OSError(errno.EINVAL, "Invalid argument")))
            with (
                patch.dict(os.environ, {"STREAMCHATRECORDER_PARENT_PID": str(parent_pid)}),
                patch.object(sys, "stdout", broken_out),
                patch.object(sys, "stderr", broken_err),
                patch.object(core, "recording_runtime", None),
                patch.object(core, "TwitchLiveChatRecorder", None),
                patch.object(core, "is_chat_recording_enabled", return_value=False),
                patch.object(core, "get_configured_proxy", return_value=None),
                patch.object(core, "check_disk_space", return_value=(10**12, False)),
                patch.object(core, "probe_recording_live_status", return_value="unknown"),
                patch.object(core, "log_retry_event"),
                patch.object(core, "play_notification_sound"),
                patch.object(core.tempfile, "gettempdir", return_value=str(directory)),
                patch.object(core.subprocess, "Popen", return_value=_FakeDownloader(returncode=1)) as popen,
            ):
                result = core.run_yt_dlp_with_retry(
                    ["fake-yt-dlp", "-o", str(output)],
                    str(output),
                    max_attempts=None,
                    base_delay=0,
                    min_duration_seconds=0,
                    post_stream_check_seconds=0,
                    channel_name="alinadef",
                )
            self.assertIsNone(result)
            popen.assert_called_once()
            self.assertTrue(broken_out.pipe_broken)

    def test_active_recording_finalizes_media_when_parent_dies_and_pipe_breaks(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            output = directory / "record.mp4"
            Path(str(output) + ".part").write_bytes(b"media" * 1000)

            with subprocess.Popen([sys.executable, "-c", "pass"]) as helper:
                helper.wait(timeout=5)
                parent_pid = helper.pid
            fake = _FakeDownloader(returncode=None)

            def finalize(path):
                part = Path(str(path) + ".part")
                if part.is_file():
                    part.replace(path)
                return str(path) if path and Path(path).is_file() else None

            broken_out = PipeSafeTextStream(_RaisingPipeStream(lambda: OSError(errno.EINVAL, "Invalid argument")))
            broken_err = PipeSafeTextStream(_RaisingPipeStream(lambda: OSError(errno.EINVAL, "Invalid argument")))
            with (
                patch.dict(os.environ, {"STREAMCHATRECORDER_PARENT_PID": str(parent_pid)}),
                patch.object(sys, "stdout", broken_out),
                patch.object(sys, "stderr", broken_err),
                patch.object(core, "recording_runtime", None),
                patch.object(core, "TwitchLiveChatRecorder", None),
                patch.object(core, "is_chat_recording_enabled", return_value=False),
                patch.object(core, "get_configured_proxy", return_value=None),
                patch.object(core, "check_disk_space", return_value=(10**12, False)),
                patch.object(core, "probe_recording_live_status", return_value="unknown"),
                patch.object(core, "finalize_part_file", side_effect=finalize),
                patch.object(core, "stop_recording_process", side_effect=lambda p, **kw: p.terminate()),
                patch.object(core, "log_retry_event"),
                patch.object(core, "play_notification_sound"),
                patch.object(core.tempfile, "gettempdir", return_value=str(directory)),
                patch.object(core.subprocess, "Popen", return_value=fake),
            ):
                result = core.run_yt_dlp_with_retry(
                    ["fake-yt-dlp", "-o", str(output)],
                    str(output),
                    max_attempts=None,
                    base_delay=0,
                    min_duration_seconds=0,
                    post_stream_check_seconds=0,
                    channel_name="alinadef",
                )
            self.assertEqual(result, str(output))
            self.assertTrue(output.is_file())

    @unittest.skipUnless(importlib.util.find_spec("PySide6") is not None, "PySide6 required")
    def test_launcher_passes_parent_pid_to_recording_child(self):
        from PySide6.QtWidgets import QApplication
        from lib import qt_launcher

        app = QApplication.instance() or QApplication(["SCR test"])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (
                patch.dict(os.environ, {"STREAMCHATRECORDER_DATA_DIR": str(root)}),
                patch.object(qt_launcher, "get_default_directory", return_value=str(root)),
                patch.object(qt_launcher, "load_gui_settings", return_value={"record_chat": False}),
                patch.object(qt_launcher.windows_startup, "is_autostart_enabled", return_value=False),
                patch.object(qt_launcher.channels, "load_streamer_history", return_value=[{"login": "alice"}]),
                patch.object(qt_launcher.channels, "get_cached_avatar_path", return_value=str(root / "a.png")),
                patch.object(qt_launcher, "automatic_tools_enabled", return_value=False),
                patch("lib.qt_launcher.WindowsTray"),
            ):
                launcher = qt_launcher.Launcher(Path(__file__).resolve().parents[1], auto_refresh=False)
                try:
                    with patch.object(launcher, "_spawn") as spawn:
                        launcher.startRecording("alice", True)
                    env = spawn.call_args.args[1]
                    self.assertEqual(env["STREAMCHATRECORDER_PARENT_PID"], str(os.getpid()))
                finally:
                    launcher._event_timer.stop()
                    launcher._status_timer.stop()
                    launcher._session_timer.stop()
                    launcher._pool.shutdown()
                    launcher._tray_pool.shutdown()


if __name__ == "__main__":
    unittest.main()
