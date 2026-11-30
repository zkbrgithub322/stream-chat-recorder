import os
import io
import contextlib
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, MagicMock, Mock
from types import SimpleNamespace

import stream_chat_recorder
from lib import connection_policy


class TestWatchdogSupervisor(unittest.TestCase):
    def test_strip_proxy_args_space_separated(self):
        cmd = ["yt-dlp", "--hls-use-mpegts", "--proxy", "http://127.0.0.1:8080", "-o", "video.mp4"]
        clean = stream_chat_recorder.strip_proxy_args(cmd)
        self.assertEqual(clean, ["yt-dlp", "--hls-use-mpegts", "-o", "video.mp4"])

    def test_strip_proxy_args_equals(self):
        cmd = ["yt-dlp", "--proxy=http://127.0.0.1:8080", "-o", "video.mp4"]
        clean = stream_chat_recorder.strip_proxy_args(cmd)
        self.assertEqual(clean, ["yt-dlp", "-o", "video.mp4"])

    def test_strip_proxy_args_no_proxy(self):
        cmd = ["yt-dlp", "-o", "video.mp4"]
        clean = stream_chat_recorder.strip_proxy_args(cmd)
        self.assertEqual(clean, ["yt-dlp", "-o", "video.mp4"])

    def test_is_proxy_reachable_invalid(self):
        self.assertFalse(stream_chat_recorder.is_proxy_reachable(None))
        self.assertFalse(stream_chat_recorder.is_proxy_reachable([]))
        self.assertFalse(stream_chat_recorder.is_proxy_reachable(("invalid_host", -1)))

    def test_is_proxy_reachable_real_socket(self):
        # Spin up a local loopback server to test TCP reachability
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        try:
            self.assertTrue(stream_chat_recorder.is_proxy_reachable(("127.0.0.1", port), timeout=0.5))
        finally:
            server.close()

        # Closed socket should return False
        self.assertFalse(stream_chat_recorder.is_proxy_reachable(("127.0.0.1", port), timeout=0.2))

    def test_live_options_include_socket_timeouts_and_retries(self):
        with patch.object(stream_chat_recorder, "ffmpeg_accepts_dts_delta_threshold", return_value=False):
            opts = stream_chat_recorder._download_options("ffmpeg", "auto")
        self.assertIn("--ignore-config", opts)
        self.assertEqual(opts[opts.index("--ffmpeg-location") + 1], "ffmpeg")
        self.assertIn("--socket-timeout", opts)
        idx = opts.index("--socket-timeout")
        self.assertEqual(opts[idx + 1], "15")

        self.assertIn("--retries", opts)
        idx_r = opts.index("--retries")
        self.assertEqual(opts[idx_r + 1], "3")

        self.assertIn("--fragment-retries", opts)
        idx_f = opts.index("--fragment-retries")
        self.assertEqual(opts[idx_f + 1], "3")

    def test_quick_record_preserves_route_and_ignores_external_config(self):
        with tempfile.TemporaryDirectory() as directory:
            proxy = "http://127.0.0.1:19999"
            for direct, expected_proxy in ((True, ""), (False, proxy)):
                with (
                    self.subTest(direct=direct),
                    patch.dict(os.environ, {"HTTPS_PROXY": "http://env.invalid:8080"}, clear=True),
                    patch.object(connection_policy, "_proxies_for_twitch", return_value=((proxy,), False, False)) as detect,
                    patch.object(connection_policy, "known_proxy_listeners", return_value=()),
                    patch.object(connection_policy, "_reaches_twitch", return_value=True),
                    patch.object(stream_chat_recorder, "find_external_tool", side_effect=lambda name: name),
                    patch.object(stream_chat_recorder, "ffmpeg_accepts_dts_delta_threshold", return_value=False),
                    patch.object(stream_chat_recorder, "run_yt_dlp_with_retry", return_value="recorded.mp4") as record,
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    self.assertTrue(stream_chat_recorder.quick_record_stream(
                        "https://www.twitch.tv/TestChannel", output_dir=directory,
                        skip_chat_gui=True, wait=True, direct=direct))
                    command = record.call_args.args[0]
                    self.assertIn("https://www.twitch.tv/testchannel", command)
                    self.assertIn("--ignore-config", command)
                    self.assertEqual(command[command.index("--proxy") + 1], expected_proxy)
                    self.assertEqual(command[command.index("--socket-timeout") + 1], "15")
                    self.assertEqual(command[command.index("--wait-for-video") + 1], "30")
                    self.assertNotIn("--live-from-start", command)
                    self.assertIn("--no-live-from-start", command)
                    self.assertEqual(detect.call_count, int(not direct))
                    self.assertEqual(dict(os.environ), {"HTTPS_PROXY": "http://env.invalid:8080"})

    def test_record_direct_cli_flag_requires_recording(self):
        with patch.object(stream_chat_recorder, "quick_record_stream", return_value=True) as record:
            self.assertEqual(stream_chat_recorder.main_cli(["--record", "testchannel", "--record-direct"]), 0)
            self.assertTrue(record.call_args.kwargs["direct"])

        with contextlib.redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit) as invalid:
            stream_chat_recorder.main_cli(["--record-direct"])
        self.assertEqual(invalid.exception.code, 2)
        self.assertIn("--record CHANNEL", errors.getvalue())

    def test_quick_record_applies_quality_to_the_live_command(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(stream_chat_recorder, "find_external_tool", side_effect=lambda name: name),
            patch.object(stream_chat_recorder, "ffmpeg_accepts_dts_delta_threshold", return_value=False),
            patch.object(stream_chat_recorder, "run_yt_dlp_with_retry", return_value="stream.mp4") as record,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            for quality in ("auto", "720", "1080", "1440"):
                with self.subTest(quality=quality):
                    self.assertTrue(stream_chat_recorder.quick_record_stream(
                        "testchannel", skip_chat_gui=True, output_dir=directory,
                        wait=True, direct=True, quality=quality))
                    command = record.call_args.args[0]
                    if quality == "auto":
                        self.assertNotIn("--format-sort", command)
                    else:
                        self.assertEqual(command[command.index("--format"):command.index("--format") + 5],
                                         ["--format", "b/bv*+ba", "--format-sort-force", "--format-sort", f"res:{quality}"])
                    self.assertIn("--wait-for-video", command)

    def test_record_quality_cli_forwards_the_preference(self):
        for flags, expected in (([], "auto"), (["--record-quality", "1440"], "1440")):
            with self.subTest(flags=flags), patch.object(stream_chat_recorder, "quick_record_stream", return_value=True) as record:
                self.assertEqual(stream_chat_recorder.main_cli(["--record", "testchannel", *flags]), 0)
                self.assertEqual(record.call_args.kwargs["quality"], expected)

    def test_record_quality_cli_rejects_non_recording_or_unsupported_quality(self):
        for flags, expected in ((["--record-quality", "720"], "--record CHANNEL"),
                                (["--record", "testchannel", "--record-quality", "480"], "invalid choice")):
            with (
                self.subTest(flags=flags),
                patch.object(stream_chat_recorder, "quick_record_stream") as record,
                contextlib.redirect_stderr(io.StringIO()) as errors,
                self.assertRaises(SystemExit) as invalid,
            ):
                stream_chat_recorder.main_cli(flags)
            self.assertEqual(invalid.exception.code, 2)
            self.assertIn(expected, errors.getvalue())
            record.assert_not_called()

    def test_record_accepts_only_channel_names_and_twitch_channel_links(self):
        for value in ("https://example.invalid/alpha", "https://twitch.tv/videos/1", "a/../../x", "ftp://twitch.tv/alpha"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                stream_chat_recorder._channel_login(value)

    def test_removed_cli_flag_rejects_recording_before_startup(self):
        argv = ["stream_chat_recorder.py", "--record", "testchannel", "--from-start"]
        with patch.object(sys, "argv", argv), \
             patch.object(stream_chat_recorder, "quick_record_stream") as record, \
             contextlib.redirect_stderr(io.StringIO()) as errors:
            with self.assertRaises(SystemExit) as invalid:
                stream_chat_recorder.main_cli()
        self.assertEqual(invalid.exception.code, 2)
        self.assertIn("unrecognized arguments: --from-start", errors.getvalue())
        record.assert_not_called()

    def test_collect_recorded_parts_ordering_and_part1_naming(self):
        with tempfile.TemporaryDirectory() as td:
            base_file = os.path.join(td, "stream.mp4")
            part1_file = os.path.join(td, "stream_part1.mp4")
            part2_file = os.path.join(td, "stream_part2.mp4")

            with open(part1_file, "wb") as f:
                f.write(b"data1" * 100)
            with open(part2_file, "wb") as f:
                f.write(b"data2" * 100)

            parts = stream_chat_recorder.collect_recorded_parts(base_file, 2, current_output=part2_file)
            self.assertIn(part1_file, parts)
            self.assertIn(part2_file, parts)
            self.assertEqual(len(parts), 2)

    @patch("stream_chat_recorder.get_configured_proxy", return_value=("127.0.0.1", 19999))
    @patch("stream_chat_recorder.is_proxy_reachable", return_value=False)
    @patch("stream_chat_recorder.time.sleep", return_value=None)
    def test_direct_fallback_activates_after_proxy_failures(self, mock_sleep, mock_reach, mock_proxy):
        commands_run = []

        class DummyProc:
            def __init__(self, cmd, *a, **kw):
                self.cmd = cmd
                self.pid = 9999
                self.returncode = 1
                self.stdout = MagicMock()
                self.stdout.readline.return_value = ""
                commands_run.append(list(cmd))

            def poll(self):
                return self.returncode

            def wait(self, **kwargs):
                return self.returncode

        with patch("subprocess.Popen", side_effect=DummyProc), \
             patch.object(stream_chat_recorder, "recording_runtime", None), \
             patch.object(stream_chat_recorder, "TwitchLiveChatRecorder", None), \
             patch.object(stream_chat_recorder, "is_chat_recording_enabled", return_value=False), \
             patch.object(stream_chat_recorder, "log_retry_event"), \
             patch.object(stream_chat_recorder, "play_notification_sound"), \
             patch.object(stream_chat_recorder, "check_disk_space", return_value=(10**12, False)):
            with tempfile.TemporaryDirectory() as td:
                out_path = os.path.join(td, "stream.mp4")
                initial_cmd = ["yt-dlp", "--proxy", "http://127.0.0.1:19999", "-o", out_path]
                # Run with max_attempts=4 so it fails 3 times with proxy, then 4th runs direct fallback
                res = stream_chat_recorder.run_yt_dlp_with_retry(
                    initial_cmd, output_path=out_path, max_attempts=4,
                    base_delay=0.01, channel_name="testchan"
                )
                self.assertFalse(res)
                yt_cmds = [c for c in commands_run if c and "yt-dlp" in c[0]]
                # First 3 commands should have had proxy
                self.assertIn("--proxy", yt_cmds[0])
                self.assertIn("--proxy", yt_cmds[1])
                self.assertIn("--proxy", yt_cmds[2])
                # Empty proxy explicitly disables Windows registry discovery.
                self.assertEqual(yt_cmds[3][yt_cmds[3].index("--proxy") + 1], "")


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        threading.Event().wait(0.001)


class FakeDownloader:
    """Owned fake process; termination is reaped only by wait(), like Popen."""
    def __init__(self, *, returncode=None, output=""):
        self.returncode = returncode
        self.stdout = io.StringIO(output)
        self.pid = 999999
        self.stopped = threading.Event()
        self.wait_count = 0
        self.terminate_count = 0

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminate_count += 1
        self.stopped.set()

    def kill(self):
        self.stopped.set()

    def wait(self, timeout=None):
        self.wait_count += 1
        if self.returncode is None:
            if not self.stopped.wait(timeout):
                raise stream_chat_recorder.subprocess.TimeoutExpired("fake-downloader", timeout)
            if self.returncode is None:
                self.returncode = -15
        return self.returncode


class WatchdogRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.directory = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.clock = FakeClock()
        self.stack.enter_context(patch.object(stream_chat_recorder, "time", SimpleNamespace(
            monotonic=self.clock.monotonic, sleep=self.clock.sleep)))
        self.stack.enter_context(patch.object(stream_chat_recorder.tempfile, "gettempdir", return_value=str(self.directory)))
        self.stack.enter_context(patch.object(stream_chat_recorder.sys, "platform", "linux"))
        for name, value in (("recording_runtime", None), ("TwitchLiveChatRecorder", None)):
            self.stack.enter_context(patch.object(stream_chat_recorder, name, value))
        for name, value in (("is_chat_recording_enabled", False), ("get_configured_proxy", None),
                            ("check_disk_space", (10**12, False)), ("get_ffprobe_path", "ffprobe")):
            self.stack.enter_context(patch.object(stream_chat_recorder, name, return_value=value))
        for name in ("log_retry_event", "play_notification_sound", "report_av_length_mismatch"):
            self.stack.enter_context(patch.object(stream_chat_recorder, name))
        self.stack.enter_context(patch.object(stream_chat_recorder, "probe_recording_live_status", return_value="unknown"))
        self.stack.enter_context(patch.object(stream_chat_recorder, "finalize_part_file", side_effect=self.finalize))

    @staticmethod
    def finalize(output):
        if not output:
            return None
        path = Path(output)
        partial = Path(str(output) + ".part")
        if partial.is_file():
            partial.replace(path)
        return str(path) if path.is_file() else None

    def run_recording(self, output, **kwargs):
        return stream_chat_recorder.run_yt_dlp_with_retry(["fake-yt-dlp", "-o", str(output)],
            str(output), base_delay=0, min_duration_seconds=0, post_stream_check_seconds=0,
            channel_name="offline_unit_test", **kwargs)

    def test_main_watchdog_preserves_part1_and_retries_new_filename(self):
        output = self.directory / "record.mp4"
        stalled = FakeDownloader()
        calls = []

        def launch(command, **kwargs):
            calls.append(command)
            path = Path(command[command.index("-o") + 1])
            if len(calls) == 1:
                Path(str(path) + ".part").write_bytes(b"x" * 70000)
                return stalled
            path.write_bytes(b"next part")
            return FakeDownloader(returncode=0)

        with patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=launch):
            result = self.run_recording(output, max_attempts=2)
        self.assertEqual(result, str(self.directory / "record_part2.mp4"))
        self.assertEqual((self.directory / "record_part1.mp4").stat().st_size, 70000)
        self.assertGreater(stalled.wait_count, 0)
        self.assertEqual(stalled.terminate_count, 1)
        self.assertIsNotNone(stalled.returncode)

    def test_reconnect_watchdog_reaps_before_finalizing_partial(self):
        output = self.directory / "record_part2.mp4"
        process = FakeDownloader()
        def launch(*args, **kwargs):
            Path(str(output) + ".part").write_bytes(b"x" * 70000)
            return process
        finalize = Mock(side_effect=lambda path: self.finalize(path) if process.returncode is not None else self.fail("finalized a live child"))
        with patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=launch), \
             patch.object(stream_chat_recorder, "finalize_part_file", finalize):
            result, _ = stream_chat_recorder.wait_for_reconnect_and_record(
                ["fake-yt-dlp", "-o", "unused"], str(output), 100, 1, "offline_unit_test")
        self.assertEqual(result, str(output))
        self.assertTrue(output.is_file())
        self.assertGreater(process.wait_count, 0)
        self.assertEqual(process.terminate_count, 1)

    def test_reconnect_success_without_media_never_returns_phantom_path(self):
        output = self.directory / "missing.mp4"
        with patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=lambda *a, **k: FakeDownloader(returncode=0)) as launch:
            result, _ = stream_chat_recorder.wait_for_reconnect_and_record(
                ["fake-yt-dlp", "-o", "unused"], str(output), 1, 1, "offline_unit_test")
        self.assertIsNone(result)
        self.assertFalse(output.exists())
        self.assertEqual(launch.call_count, 1, "the expired reconnect window must not launch another probe")

    def test_direct_reconnect_disables_proxy_and_cleans_environment(self):
        output = self.directory / "part2.mp4"
        def launch_process(*args, **kwargs):
            output.write_bytes(b"media")
            return FakeDownloader(returncode=0)
        with patch.dict(os.environ, {"HTTP_PROXY": "http://old", "https_proxy": "http://old", "ALL_PROXY": "socks5://old"}), \
             patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=launch_process) as launch:
            stream_chat_recorder.wait_for_reconnect_and_record(
                ["fake-yt-dlp", "--proxy", "", "-o", "unused"], str(output), 1, 1, "offline_unit_test")
        command, env = launch.call_args.args[0], launch.call_args.kwargs["env"]
        self.assertEqual(command[command.index("--proxy") + 1], "")
        self.assertFalse(any(key.lower() in ("http_proxy", "https_proxy", "all_proxy") for key in env))

    def test_direct_recording_starts_with_direct_chat_and_timing_probe(self):
        output = self.directory / "record.mp4"
        chat = Mock(thread=None)
        runtime = Mock(direct_mode=False)
        runtime.session.data = {"session_id": "test-session", "created_wall_time": 1,
                                "created_monotonic_time": 2}
        runtime.start_segment.return_value = None
        with patch.dict(os.environ, {"HTTPS_PROXY": "http://env.invalid:8080"}), \
             patch.object(stream_chat_recorder, "get_configured_proxy") as detect, \
             patch.object(stream_chat_recorder, "TwitchLiveChatRecorder", return_value=chat) as chat_type, \
             patch.object(stream_chat_recorder, "is_chat_recording_enabled", return_value=True), \
             patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=lambda *a, **k: FakeDownloader(returncode=1)) as launch, \
             contextlib.redirect_stdout(io.StringIO()) as log:
            self.assertFalse(stream_chat_recorder.run_yt_dlp_with_retry(
                ["fake-yt-dlp", "-o", str(output), "--proxy", ""], str(output),
                max_attempts=2, base_delay=0, min_duration_seconds=0, post_stream_check_seconds=0,
                channel_name="offline_unit_test", runtime=runtime))

        detect.assert_not_called()
        self.assertIsNone(chat_type.call_args.kwargs["proxy"])
        chat.start.assert_called_once()
        chat.request_direct_mode.assert_not_called()
        self.assertNotIn("[DIRECT_FALLBACK]", log.getvalue())
        self.assertEqual(launch.call_count, 2)
        for call in launch.call_args_list:
            command, environment = call.args[0], call.kwargs["env"]
            self.assertEqual(command[command.index("--proxy") + 1], "")
            self.assertFalse(any(key.lower() in ("http_proxy", "https_proxy", "all_proxy") for key in environment))
        network_calls = [call[0] for call in runtime.mock_calls if call[0] in ("set_network_mode", "start_segment")]
        self.assertEqual(network_calls, ["set_network_mode", "start_segment"] * 2)
        self.assertEqual(runtime.set_network_mode.call_args.kwargs, {"direct": True})

    def test_broken_upstream_with_live_proxy_port_switches_after_three_errors(self):
        calls = []
        chat = Mock(thread=Mock())
        chat.thread.is_alive.return_value = True
        with patch.object(stream_chat_recorder, "get_configured_proxy", return_value=("127.0.0.1", 19999)), \
             patch.object(stream_chat_recorder, "is_proxy_reachable", return_value=True), \
             patch.object(stream_chat_recorder, "TwitchLiveChatRecorder", return_value=chat), \
             patch.object(stream_chat_recorder, "is_chat_recording_enabled", return_value=True), \
             patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=lambda command, **kw: calls.append((command, kw)) or FakeDownloader(returncode=1)):
            self.assertFalse(self.run_recording(self.directory / "record.mp4", max_attempts=4))
        command, options = calls[3]
        self.assertEqual(command[command.index("--proxy") + 1], "")
        self.assertFalse(any(key.lower() in ("http_proxy", "https_proxy", "all_proxy") for key in options["env"]))
        chat.request_direct_mode.assert_called_once()

    def test_normal_offline_messages_do_not_activate_direct_fallback(self):
        calls = []
        with patch.object(stream_chat_recorder, "get_configured_proxy", return_value=("127.0.0.1", 19999)), \
             patch.object(stream_chat_recorder, "is_proxy_reachable", return_value=True), \
             patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=lambda command, **kw: calls.append(command) or FakeDownloader(
                 returncode=1, output="ERROR: The channel is not currently live\n")):
            self.assertFalse(self.run_recording(self.directory / "record.mp4", max_attempts=4))
        self.assertFalse(any("--proxy" in command and command[command.index("--proxy") + 1] == "" for command in calls))

    def test_cancel_resumed_recording_stops_child_and_keeps_media(self):
        output = self.directory / "record_part2.mp4"
        process = FakeDownloader()
        original_poll = process.poll

        def poll():
            (self.directory / "stop_offline_unit_test.flag").touch()
            return original_poll()

        process.poll = poll
        def launch(*args, **kwargs):
            Path(str(output) + ".part").write_bytes(b"recorded")
            return process
        with patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=launch):
            result, _ = stream_chat_recorder.wait_for_reconnect_and_record(
                ["fake-yt-dlp", "-o", "unused"], str(output), 10, 1, "offline_unit_test")
        self.assertEqual(result, str(output))
        self.assertTrue(output.exists())
        self.assertIsNotNone(process.returncode)
        self.assertTrue((self.directory / "stop_offline_unit_test.flag").exists())

    def test_reconnect_refuses_occupied_candidate_without_touching_old_media(self):
        for suffix in ("", ".part"):
            with self.subTest(suffix=suffix):
                output = self.directory / ("occupied" + suffix.replace(".", "_") + ".mp4")
                old = Path(str(output) + suffix)
                old.write_bytes(b"irreplaceable prior recording")
                with patch.object(stream_chat_recorder.subprocess, "Popen") as launch:
                    with self.assertRaises(FileExistsError):
                        stream_chat_recorder.wait_for_reconnect_and_record(
                            ["fake-yt-dlp", "-o", "unused"], str(output), 1, 1, "offline_unit_test")
                launch.assert_not_called()
                self.assertEqual(old.read_bytes(), b"irreplaceable prior recording")

    def test_stop_helper_never_targets_exited_process(self):
        process = Mock()
        process.poll.return_value = 0
        with patch.object(stream_chat_recorder.subprocess, "run") as run:
            stream_chat_recorder.stop_recording_process(process)
        run.assert_not_called()
        process.terminate.assert_not_called()
        process.kill.assert_not_called()

    def test_keyboard_interrupt_stops_owned_child_before_finalizing(self):
        output = self.directory / "record.mp4"
        Path(str(output) + ".part").write_bytes(b"media" * 2000)
        process = FakeDownloader()
        original_wait = process.wait
        interrupted = False

        def wait(timeout=None):
            nonlocal interrupted
            if not interrupted:
                interrupted = True
                raise KeyboardInterrupt
            return original_wait(timeout)

        process.wait = wait
        with patch.object(stream_chat_recorder.subprocess, "Popen", return_value=process):
            result = self.run_recording(output)
        self.assertEqual(result, str(output))
        self.assertTrue(output.exists())
        self.assertIsNotNone(process.returncode)
        self.assertEqual(process.terminate_count, 1)

    def test_stop_helper_escalates_with_bounded_wait(self):
        process = Mock(pid=999999)
        process.poll.return_value = None
        process.wait.side_effect = [stream_chat_recorder.subprocess.TimeoutExpired("fake", 0.1), -9]
        stream_chat_recorder.stop_recording_process(process, timeout=0.1)
        process.kill.assert_called_once()
        self.assertEqual([call.kwargs["timeout"] for call in process.wait.call_args_list], [0.1, 0.1])

    def test_unknown_watchdog_is_not_a_network_error_and_finalizes_last_attempt(self):
        output = self.directory / "record.mp4"
        process = FakeDownloader()
        def launch(*args, **kwargs):
            Path(str(output) + ".part").write_bytes(b"media" * 14000)
            return process
        log = io.StringIO()
        with patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=launch), patch.object(sys, "stdout", log):
            result = self.run_recording(output, max_attempts=1)
        self.assertFalse(result)
        self.assertTrue(output.is_file())
        self.assertIn("state=checking reason=media_stall", log.getvalue())
        self.assertIn("state=incomplete reason=retry_exhausted", log.getvalue())
        self.assertNotIn("[NETWORK_ERROR]", log.getvalue())
        self.assertNotIn("state=ended", log.getvalue())

    def test_watchdog_confirmed_offline_uses_bounded_restart_window(self):
        output = self.directory / "record.mp4"
        process = FakeDownloader()
        def launch(*args, **kwargs):
            Path(str(output) + ".part").write_bytes(b"media" * 14000)
            return process
        log = io.StringIO()
        with patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=launch), \
             patch.object(stream_chat_recorder, "probe_recording_live_status", return_value="offline"), \
             patch.object(stream_chat_recorder, "wait_for_reconnect_and_record", return_value=(None, None)) as reconnect, \
             patch.object(sys, "stdout", log):
            result = stream_chat_recorder.run_yt_dlp_with_retry(["fake-yt-dlp", "-o", str(output)], str(output),
                min_duration_seconds=0, post_stream_check_seconds=12, base_delay=0, channel_name="offline_unit_test")
        self.assertEqual(result, str(output))
        self.assertEqual(reconnect.call_args.args[2], 12)
        self.assertIn("state=reconnecting reason=offline", log.getvalue())
        self.assertIn("state=ended reason=completed", log.getvalue())
        self.assertNotIn("[NETWORK_ERROR]", log.getvalue())

    def test_smart_reconnect_budget_thresholds(self):
        cases = (
            ("wait_two_hours", ["--wait-for-video", "30"], 7500, 300, 3600),
            ("below_threshold", [], 5399, 5399, 3600),
            ("exact_threshold", [], 5400, 5400, 3600),
            ("above_threshold", [], 5401, 5401, 1500),
            ("media_longer_than_run_time", [], 30, 7200, 1500),
            ("unknown_media", [], 7200, None, 3600),
        )
        for label, options, process_seconds, media_seconds, expected in cases:
            with self.subTest(case=label):
                output = self.directory / (label + ".mp4")
                def launch(*args, **kwargs):
                    self.clock.now += process_seconds
                    Path(str(output) + ".part").write_bytes(b"media" * 14000)
                    return FakeDownloader(returncode=0)

                with patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=launch), \
                     patch("lib.recording_runtime.recorded_media_duration_seconds", return_value=media_seconds), \
                     patch.object(stream_chat_recorder, "wait_for_reconnect_and_record", return_value=(None, None)) as reconnect:
                    result = stream_chat_recorder.run_yt_dlp_with_retry(["fake-yt-dlp", *options, "-o", str(output)],
                        str(output), base_delay=0, channel_name="offline_unit_test")
                self.assertEqual(result, str(output))
                self.assertEqual(reconnect.call_args.args[2], expected)
                self.assertEqual(reconnect.call_args.kwargs["reason"],
                                 "short_stream" if expected == 3600 else "post_stream")

    def test_retained_media_accumulates_across_retry_and_successive_reconnect(self):
        output = self.directory / "record.mp4"
        attempts = []
        windows = []

        def launch(command, **kwargs):
            attempts.append(command)
            path = Path(command[command.index("-o") + 1])
            self.clock.now += 7200
            Path(str(path) + ".part").write_bytes(b"retained media")
            return FakeDownloader(returncode=1 if len(attempts) == 1 else 0)

        def reconnect(command, candidate, budget, *args, **kwargs):
            windows.append((budget, kwargs["reason"]))
            if len(windows) == 1:
                Path(candidate).write_bytes(b"new media")
                return candidate, 7200
            return None, None

        with patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=launch), \
             patch("lib.recording_runtime.recorded_media_duration_seconds", side_effect=[5000, 400, 1]) as measure, \
             patch.object(stream_chat_recorder, "wait_for_reconnect_and_record", side_effect=reconnect):
            result = stream_chat_recorder.run_yt_dlp_with_retry(["fake-yt-dlp", "-o", str(output)], str(output),
                base_delay=0, channel_name="offline_unit_test")
        self.assertEqual(result, str(self.directory / "record_part3.mp4"))
        self.assertEqual(windows, [(3600, "short_stream"), (1500, "post_stream")])
        self.assertEqual(measure.call_count, 3)

    def test_overlapping_verified_intervals_do_not_shorten_the_window(self):
        output = self.directory / "record.mp4"
        runtime = Mock(direct_mode=False, ffprobe_bin="ffprobe")
        runtime.start_segment.return_value.command.side_effect = lambda command: command
        windows = []

        def launch(*args, **kwargs):
            output.write_bytes(b"media")
            return FakeDownloader(returncode=0)

        def reconnect(command, candidate, budget, *args, **kwargs):
            windows.append(budget)
            if len(windows) == 1:
                Path(candidate).write_bytes(b"overlapping media")
                return candidate, 100
            return None, None

        with patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=launch), \
             patch("lib.recording_runtime.recorded_media_duration_seconds", return_value=3600), \
             patch("lib.recording_runtime.recorded_broadcast_age_seconds", return_value=None), \
             patch("lib.recording_runtime.recorded_media_interval", return_value=(1_700_000_000, 1_700_003_600)), \
             patch.object(stream_chat_recorder, "wait_for_reconnect_and_record", side_effect=reconnect):
            result = stream_chat_recorder.run_yt_dlp_with_retry(["fake-yt-dlp", "-o", str(output)],
                str(output), base_delay=0, channel_name="offline_unit_test", runtime=runtime)
        self.assertEqual(result, str(self.directory / "record_part2.mp4"))
        self.assertEqual(windows, [3600, 3600])

    def test_evidenced_broadcast_age_accounts_for_joining_late(self):
        output = self.directory / "late_join.mp4"
        runtime = Mock(direct_mode=False, ffprobe_bin="ffprobe")
        runtime.start_segment.return_value.command.side_effect = lambda command: command
        def launch(*args, **kwargs):
            output.write_bytes(b"recent media")
            return FakeDownloader(returncode=0)
        with patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=launch), \
             patch("lib.recording_runtime.recorded_media_duration_seconds", return_value=300), \
             patch("lib.recording_runtime.recorded_broadcast_age_seconds", return_value=7200), \
             patch("lib.recording_runtime.recorded_media_interval", return_value=None), \
             patch.object(stream_chat_recorder, "wait_for_reconnect_and_record", return_value=(None, None)) as reconnect:
            stream_chat_recorder.run_yt_dlp_with_retry(["fake-yt-dlp", "-o", str(output)], str(output),
                base_delay=0, channel_name="offline_unit_test", runtime=runtime)
        self.assertEqual(reconnect.call_args.args[2], 1500)

    def test_internal_broadcast_marker_is_hidden_if_observer_fails(self):
        process = FakeDownloader(returncode=0, output='__VODRECOVERY_BROADCAST__{"id":"123"}\nordinary diagnostic\n')
        observer = Mock()
        observer.observe_line.side_effect = [ValueError("invalid marker"), False]
        log = io.StringIO()
        with patch.object(sys, "stdout", log), patch.object(stream_chat_recorder, "logger"):
            stream_chat_recorder._forward_recording_output(process, observer)
        self.assertEqual(log.getvalue(), "ordinary diagnostic\n")

    def test_recorded_wait_retry_drops_internal_wait_and_finishes_after_offline_window(self):
        output = self.directory / "record.mp4"
        process = FakeDownloader()
        commands = []
        def launch(command, **kwargs):
            commands.append(command)
            if len(commands) == 1:
                Path(str(output) + ".part").write_bytes(b"media" * 14000)
                return process
            return FakeDownloader(returncode=1, output="ERROR: The channel is not currently live\n")
        log = io.StringIO()
        with patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=launch), \
             patch.object(stream_chat_recorder, "wait_for_reconnect_and_record", return_value=(None, None)) as reconnect, \
             patch.object(sys, "stdout", log):
            result = stream_chat_recorder.run_yt_dlp_with_retry(["fake-yt-dlp", "--wait-for-video", "30", "-o", str(output)],
                str(output), min_duration_seconds=0, post_stream_check_seconds=12, base_delay=0,
                max_attempts=3, channel_name="offline_unit_test")
        self.assertTrue(result and Path(result).is_file())
        self.assertNotIn("--wait-for-video", commands[1])
        self.assertEqual(reconnect.call_count, 1)
        self.assertIn("state=reconnecting reason=offline", log.getvalue())
        self.assertNotIn("[NETWORK_ERROR]", log.getvalue())

    def test_three_unknown_stalls_can_try_direct_without_claiming_network_error(self):
        output = self.directory / "record.mp4"
        commands = []
        def launch(command, **kwargs):
            commands.append(command)
            destination = Path(command[command.index("-o") + 1])
            if len(commands) <= 3:
                Path(str(destination) + ".part").write_bytes(b"media" * 14000)
                return FakeDownloader()
            destination.write_bytes(b"resumed media")
            return FakeDownloader(returncode=0)
        log = io.StringIO()
        with patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=launch), \
             patch.object(stream_chat_recorder, "get_configured_proxy", return_value=("127.0.0.1", 19999)), \
             patch.object(stream_chat_recorder, "is_proxy_reachable", return_value=True), \
             patch.object(sys, "stdout", log):
            result = self.run_recording(output, max_attempts=4)
        self.assertTrue(result and Path(result).is_file())
        self.assertEqual(commands[3][commands[3].index("--proxy") + 1], "")
        self.assertIn("[DIRECT_FALLBACK]", log.getvalue())
        self.assertNotIn("[NETWORK_ERROR]", log.getvalue())

    def test_source_confirmed_without_bytes_has_startup_deadline(self):
        process = FakeDownloader(output='__VODRECOVERY_SOURCE__"https://example.invalid/live.m3u8?token=SECRET"\n')
        log = io.StringIO()
        with patch.object(stream_chat_recorder.subprocess, "Popen", return_value=process), patch.object(sys, "stdout", log):
            self.assertFalse(self.run_recording(self.directory / "record.mp4", max_attempts=1))
        self.assertGreaterEqual(self.clock.now, 60)
        self.assertIn("state=checking reason=startup_timeout", log.getvalue())
        self.assertEqual(process.terminate_count, 1)
        self.assertNotIn("SECRET", log.getvalue())

    def test_offline_wait_clears_startup_deadline_and_waits_until_cancelled(self):
        process = FakeDownloader(output='__VODRECOVERY_SOURCE__"https://example.invalid/live.m3u8"\n'
            "ERROR: The channel is not currently live\n[download] Remaining time until next attempt: 30 seconds\n")
        original_sleep = self.clock.sleep
        def sleep(seconds):
            original_sleep(seconds)
            if self.clock.now > 180:
                (self.directory / "stop_offline_unit_test.flag").touch()
        log = io.StringIO()
        with patch.object(stream_chat_recorder.time, "sleep", side_effect=sleep), \
             patch.object(stream_chat_recorder.subprocess, "Popen", return_value=process), patch.object(sys, "stdout", log):
            self.assertIsNone(self.run_recording(self.directory / "record.mp4", max_attempts=1))
        self.assertGreater(self.clock.now, 180)
        self.assertIn("state=waiting reason=offline", log.getvalue())
        self.assertIn("state=cancelled reason=no_media", log.getvalue())
        self.assertNotIn("reason=startup_timeout", log.getvalue())
        self.assertNotIn("[WATCHDOG_STALL]", log.getvalue())

    def test_small_but_growing_media_disarms_startup_deadline(self):
        output = self.directory / "record.mp4"
        process = FakeDownloader(output='__VODRECOVERY_SOURCE__"https://example.invalid/live.m3u8"\nframe=1 time=00:00:01.00\n')
        original_sleep = self.clock.sleep
        def sleep(seconds):
            original_sleep(seconds)
            with output.open("ab") as stream:
                stream.write(b"x")
            if self.clock.now > 90:
                process.returncode = 0
                process.stopped.set()
        def launch(*args, **kwargs):
            output.write_bytes(b"x" * 2048)
            return process
        log = io.StringIO()
        with patch.object(stream_chat_recorder.time, "sleep", side_effect=sleep), \
             patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=launch), patch.object(sys, "stdout", log):
            self.assertEqual(self.run_recording(output, max_attempts=1), str(output))
        self.assertGreater(self.clock.now, 90)
        self.assertEqual(process.terminate_count, 0)
        self.assertNotIn("reason=startup_timeout", log.getvalue())
        self.assertNotIn("[WATCHDOG_STALL]", log.getvalue())

    def test_retry_exhaustion_processes_last_partial_and_retains_failure_status(self):
        output = self.directory / "record.mp4"
        chat = Mock(thread=Mock())
        chat.thread.is_alive.return_value = True
        runtime = Mock(direct_mode=False)
        runtime.session.data = {"session_id": "test-session", "created_wall_time": 0, "created_monotonic_time": 0}
        capture = Mock()
        capture.command.side_effect = lambda command: command
        capture.observe_line.return_value = False
        runtime.start_segment.return_value = capture
        def launch(*args, **kwargs):
            Path(str(output) + ".part").write_bytes(b"last recoverable media")
            return FakeDownloader(returncode=1, output="ERROR: Connection reset by peer\n")
        with patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=launch), \
             patch.object(stream_chat_recorder, "TwitchLiveChatRecorder", return_value=chat), \
             patch.object(stream_chat_recorder, "is_chat_recording_enabled", return_value=True), \
             patch.object(stream_chat_recorder, "process_chat_for_recording") as process_chat:
            self.assertFalse(self.run_recording(output, max_attempts=1, runtime=runtime))
        self.assertTrue(output.is_file())
        process_chat.assert_called_once()
        self.assertEqual(process_chat.call_args.args[0], [str(output)])
        self.assertEqual(process_chat.call_args.kwargs["recording_session"], runtime.session)
        runtime.finish.assert_called_once_with("incomplete")

    def test_stop_tiny_current_part_still_processes_prior_recorded_part(self):
        output = self.directory / "record.mp4"
        calls = []
        chat = Mock(thread=Mock())
        chat.thread.is_alive.return_value = True
        def launch(command, **kwargs):
            calls.append(command)
            destination = Path(command[command.index("-o") + 1])
            if len(calls) == 1:
                destination.write_bytes(b"media" * 14000)
                return FakeDownloader(returncode=1)
            destination.write_bytes(b"tiny header")
            (self.directory / "stop_offline_unit_test.flag").touch()
            return FakeDownloader()
        log = io.StringIO()
        with patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=launch), \
             patch.object(stream_chat_recorder, "TwitchLiveChatRecorder", return_value=chat), \
             patch.object(stream_chat_recorder, "is_chat_recording_enabled", return_value=True), \
             patch.object(stream_chat_recorder, "process_chat_for_recording") as process_chat, patch.object(sys, "stdout", log):
            result = self.run_recording(output, max_attempts=3)
        part1 = self.directory / "record_part1.mp4"
        self.assertEqual(result, str(part1))
        self.assertEqual(part1.stat().st_size, 70000)
        self.assertEqual((self.directory / "record_part2.mp4").read_bytes(), b"tiny header")
        process_chat.assert_called_once()
        self.assertEqual(process_chat.call_args.args[0], [str(part1)])
        self.assertNotIn("state=cancelled reason=no_media", log.getvalue())

    def test_completed_capture_reports_missing_chat_overlay_and_keeps_video(self):
        output = self.directory / "record.mp4"
        chat = Mock(thread=Mock())
        chat.thread.is_alive.return_value = True

        def launch(*args, **kwargs):
            output.write_bytes(b"recorded media")
            return FakeDownloader(returncode=0)

        for status, lifecycle in (("no_comments", "ended reason=chat_empty"),
                                  ("failed", "incomplete reason=chat_processing_failed")):
            with self.subTest(status=status):
                log = io.StringIO()
                with patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=launch), \
                     patch.object(stream_chat_recorder, "TwitchLiveChatRecorder", return_value=chat), \
                     patch.object(stream_chat_recorder, "is_chat_recording_enabled", return_value=True), \
                     patch.object(stream_chat_recorder, "process_chat_for_recording", return_value=[{"status": status}]), \
                     patch.object(sys, "stdout", log):
                    self.assertEqual(self.run_recording(output), str(output))
                self.assertIn(f"[LIFECYCLE] state={lifecycle} part=1 attempt=1 has_media=1", log.getvalue())
                self.assertEqual(output.read_bytes(), b"recorded media")

    def test_success_exit_without_media_fails_before_any_reconnect_window(self):
        log = io.StringIO()
        with patch.object(stream_chat_recorder.subprocess, "Popen", return_value=FakeDownloader(returncode=0)), \
             patch.object(stream_chat_recorder, "wait_for_reconnect_and_record") as reconnect, patch.object(sys, "stdout", log):
            result = self.run_recording(self.directory / "record.mp4", max_attempts=1)
        self.assertFalse(result)
        reconnect.assert_not_called()
        self.assertIn("state=incomplete reason=retry_exhausted", log.getvalue())
        self.assertNotIn("state=ended", log.getvalue())

    def test_reconnect_startup_timeout_does_not_spend_next_attempt_deadline(self):
        output = self.directory / "record_part2.mp4"
        processes = []
        second_started = None
        def launch(*args, **kwargs):
            nonlocal second_started
            process = FakeDownloader(output='__VODRECOVERY_SOURCE__"https://example.invalid/live.m3u8"\n')
            processes.append(process)
            if len(processes) == 2:
                second_started = self.clock.now
            return process
        original_sleep = self.clock.sleep
        def sleep(seconds):
            original_sleep(seconds)
            if len(processes) == 2 and self.clock.now - second_started >= 10:
                output.write_bytes(b"resumed media" * 200)
                processes[1].returncode = 0
                processes[1].stopped.set()
        with patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=launch), \
             patch.object(stream_chat_recorder.time, "sleep", side_effect=sleep):
            result, _ = stream_chat_recorder.wait_for_reconnect_and_record(
                ["fake-yt-dlp", "-o", "unused"], str(output), 200, 1, "offline_unit_test")
        self.assertEqual(result, str(output))
        self.assertEqual(len(processes), 2)
        self.assertEqual(processes[0].terminate_count, 1)
        self.assertEqual(processes[1].terminate_count, 0)
        self.assertGreaterEqual(self.clock.now - second_started, 10)

    def test_unknown_reconnect_window_exhaustion_is_incomplete_not_ended(self):
        output = self.directory / "record.mp4"
        def launch(*args, **kwargs):
            output.write_bytes(b"original media" * 200)
            return FakeDownloader(returncode=0)
        def reconnect(*args, **kwargs):
            kwargs["lifecycle"].update(watchdog="startup_timeout", offline=False)
            return None, None
        log = io.StringIO()
        with patch.object(stream_chat_recorder.subprocess, "Popen", side_effect=launch), \
             patch.object(stream_chat_recorder, "wait_for_reconnect_and_record", side_effect=reconnect), \
             patch.object(sys, "stdout", log):
            result = stream_chat_recorder.run_yt_dlp_with_retry(["fake-yt-dlp", "-o", str(output)], str(output),
                min_duration_seconds=0, post_stream_check_seconds=12, base_delay=0, max_attempts=1,
                channel_name="offline_unit_test")
        self.assertFalse(result)
        self.assertTrue(output.is_file())
        self.assertIn("state=incomplete reason=retry_exhausted", log.getvalue())
        self.assertNotIn("state=ended", log.getvalue())


class LiveStatusProbeTests(unittest.TestCase):
    def test_probe_requires_valid_response_and_preserves_unknown(self):
        cases = (({"data": {"user": {"stream": None}}}, "offline"),
                 ({"data": {"user": {"stream": {"id": "live-stream"}}}}, "live"),
                 ({"data": {"user": None}}, "unknown"),
                 ({"errors": [{"message": "upstream failure"}], "data": {"user": {"stream": None}}}, "unknown"),
                 ({"data": {}}, "unknown"))
        for response_data, expected in cases:
            with self.subTest(expected=expected, data=response_data):
                session = Mock()
                session.post.return_value.json.return_value = response_data
                with patch.object(stream_chat_recorder.requests, "Session") as factory:
                    factory.return_value.__enter__.return_value = session
                    self.assertEqual(stream_chat_recorder.probe_recording_live_status("offline_unit_test", direct=True), expected)
                self.assertFalse(session.trust_env)
                self.assertEqual(session.post.call_args.kwargs["timeout"], (3, 5))

    def test_http_failure_is_unknown(self):
        session = Mock()
        session.post.side_effect = stream_chat_recorder.requests.Timeout("probe timed out")
        with patch.object(stream_chat_recorder.requests, "Session") as factory:
            factory.return_value.__enter__.return_value = session
            self.assertEqual(stream_chat_recorder.probe_recording_live_status("offline_unit_test", direct=True), "unknown")


if __name__ == "__main__":
    unittest.main()
