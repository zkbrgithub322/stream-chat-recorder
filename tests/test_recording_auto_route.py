"""Exercise automatic live routing without network access or user files."""

import contextlib
import io
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from lib import connection_policy as policy
from lib.windows_proxy_clients import Listener
import stream_chat_recorder as recording


def finished_downloader(returncode):
    process = Mock(returncode=returncode, stdout=io.StringIO())
    process.poll.return_value = returncode
    process.wait.return_value = returncode
    return process


class AutoRecordingRouteTests(unittest.TestCase):
    def test_bypass_never_guesses_a_local_route(self):
        stale = "http://stale.invalid:8080"
        listener = Listener("127.0.0.1", 8911, "Throne")
        with (
            patch.object(policy, "_proxies_for_twitch", return_value=((stale,), True, False)),
            patch.object(policy, "known_proxy_listeners", return_value=(listener,)),
            patch.object(policy, "_reaches_twitch", return_value=False) as verify,
        ):
            self.assertEqual(policy.select_recording_route(), policy.RecordingRoute(None, "windows"))
        verify.assert_called_once_with(stale)

    def test_auto_uses_only_verified_local_listener(self):
        first = Listener("127.0.0.1", 8911, "Throne")
        second = Listener("127.0.0.1", 8912, "Happ")
        stale = "http://stale.invalid:8080"
        with (
            patch.object(policy, "_proxies_for_twitch", return_value=((stale,), False, False)),
            patch.object(policy, "known_proxy_listeners", return_value=(first, second)),
            patch.object(policy, "_reaches_twitch", side_effect=(False, False, True)) as verify,
        ):
            route = policy.select_recording_route()
        self.assertEqual(route, policy.RecordingRoute("http://127.0.0.1:8912", "client", "Happ"))
        self.assertEqual(verify.call_args_list, [
            call(stale), call("http://127.0.0.1:8911"), call("http://127.0.0.1:8912"),
        ])

    def test_auto_ignores_stale_proxy_and_uses_system_route(self):
        stale = "http://stale.invalid:8080"
        output = io.StringIO()
        with (
            patch.dict(os.environ, {"HTTPS_PROXY": stale}),
            patch.object(policy, "_proxies_for_twitch", return_value=((stale,), False, False)),
            patch.object(policy, "known_proxy_listeners", return_value=()),
            patch.object(policy, "_reaches_twitch", return_value=False) as verify,
            contextlib.redirect_stdout(output),
        ):
            command = recording.configure_live_download(["fake-yt-dlp", "--wait-for-video", "30"])
            self.assertEqual(os.environ["HTTPS_PROXY"], stale)
        verify.assert_called_once_with(stale)
        self.assertEqual(policy.command_proxy_url(command), "")
        self.assertIn("системный маршрут", output.getvalue())

    def test_system_route_waits_between_failed_download_attempts(self):
        elapsed = 0

        def advance(seconds):
            nonlocal elapsed
            elapsed += seconds

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(recording, "tempfile", SimpleNamespace(gettempdir=lambda: folder)),
            patch.object(recording, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=advance)),
            patch.object(recording, "recording_runtime", None),
            patch.object(recording, "is_chat_recording_enabled", return_value=False),
            patch.object(recording, "check_disk_space", return_value=(10**12, False)),
            patch.object(recording, "log_retry_event"),
            patch.object(recording, "play_notification_sound"),
            patch.object(recording.subprocess, "Popen", side_effect=lambda *_a, **_kw: finished_downloader(1)),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            target = str(Path(folder) / "capture.mp4")
            command = ["fake-yt-dlp", "-o", target, "--proxy", ""]
            self.assertFalse(recording.run_yt_dlp_with_retry(command, target, max_attempts=2, base_delay=0.5))
        self.assertGreaterEqual(elapsed, 0.5)

    def test_auto_proxy_is_shared_until_direct_fallback_without_leaking_credentials(self):
        proxy = "http://test-user:private-secret@127.0.0.1:8191"
        stale = "http://stale.invalid:8080"
        chat = Mock(thread=None)
        runtime = Mock(direct_mode=False)
        runtime.session.data = {"session_id": "fixture-session", "created_wall_time": 1,
                                "created_monotonic_time": 2}
        runtime.start_segment.return_value = None
        output = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict(os.environ, {"HTTPS_PROXY": stale}),
            patch.object(recording, "tempfile", SimpleNamespace(gettempdir=lambda: folder)),
            patch.object(recording.recording_runtime, "RecordingRuntime", return_value=runtime) as runtime_type,
            patch.object(recording, "TwitchLiveChatRecorder", return_value=chat) as chat_type,
            patch.object(recording, "is_chat_recording_enabled", return_value=True),
            patch.object(recording, "get_configured_proxy") as rediscover,
            patch.object(recording, "get_default_directory", return_value=folder),
            patch.object(recording, "data_dir", return_value=Path(folder)),
            patch.object(recording, "get_ffprobe_path", return_value="ffprobe"),
            patch.object(recording, "check_disk_space", return_value=(10**12, False)),
            patch.object(recording, "play_notification_sound"),
            patch.object(recording, "is_proxy_reachable", return_value=True) as check_proxy,
            patch.object(recording.subprocess, "Popen", side_effect=lambda *_a, **_kw: finished_downloader(1)) as launch,
            contextlib.redirect_stdout(output),
        ):
            target = str(Path(folder) / "capture.mp4")
            command = ["fake-yt-dlp", "-o", target, "--proxy", proxy]
            self.assertFalse(recording.run_yt_dlp_with_retry(
                command, target, channel_name="fixture_route", base_delay=0, max_attempts=4,
                min_duration_seconds=0, post_stream_check_seconds=0,
            ))
            self.assertEqual(os.environ["HTTPS_PROXY"], stale)
            retry_log = (Path(folder) / "logs" / "recording-retries.log").read_text(encoding="utf-8")

        self.assertEqual(runtime_type.call_args.kwargs["proxy"], proxy)
        self.assertEqual(chat_type.call_args.kwargs["proxy"], proxy)
        rediscover.assert_not_called()
        self.assertEqual(check_proxy.call_count, 3)
        chat.request_direct_mode.assert_called_once_with()
        runtime.set_network_mode.assert_called_with(direct=True)
        self.assertEqual([policy.command_proxy_url(attempt.args[0]) for attempt in launch.call_args_list],
                         [proxy, proxy, proxy, ""])
        self.assertTrue(all(attempt.kwargs["env"]["HTTPS_PROXY"] == proxy for attempt in launch.call_args_list[:3]))
        self.assertFalse(set(policy.PROXY_ENV_KEYS) & launch.call_args.kwargs["env"].keys())
        self.assertIn("[DIRECT_FALLBACK]", output.getvalue())
        self.assertNotIn("private-secret", output.getvalue())
        self.assertNotIn("private-secret", retry_log)

    def test_reconnect_and_live_status_keep_explicit_proxy_over_inherited_env(self):
        proxy = "http://127.0.0.1:8191"
        stale = "http://stale.invalid:8080"
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "part2.mp4"

            def launch_child(*_args, **_kwargs):
                output.write_bytes(b"fixture media")
                return finished_downloader(0)

            with (
                patch.dict(os.environ, {"HTTPS_PROXY": stale}),
                patch.object(recording, "tempfile", SimpleNamespace(gettempdir=lambda: folder)),
                patch.object(recording, "finalize_part_file", side_effect=lambda path: path),
                patch.object(recording, "get_configured_proxy") as rediscover,
                patch.object(recording.subprocess, "Popen", side_effect=launch_child) as launch,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                result, _ = recording.wait_for_reconnect_and_record(
                    ["fake-yt-dlp", "-o", "unused", "--proxy", proxy],
                    str(output), 1, 1, "fixture_route",
                )
                self.assertEqual(os.environ["HTTPS_PROXY"], stale)
            self.assertEqual(result, str(output))
            self.assertEqual(policy.command_proxy_url(launch.call_args.args[0]), proxy)
            self.assertEqual(launch.call_args.kwargs["env"]["HTTPS_PROXY"], proxy)
            rediscover.assert_not_called()

        response = Mock()
        response.json.return_value = {"data": {"user": {"stream": {"id": "1"}}}}
        with (
            patch.dict(os.environ, {"HTTPS_PROXY": stale}),
            patch.object(recording.requests, "Session") as make_session,
            patch.object(recording, "get_configured_proxy") as rediscover,
        ):
            session = make_session.return_value.__enter__.return_value
            session.post.return_value = response
            self.assertEqual(recording.probe_recording_live_status("fixture_route", proxy_url=proxy), "live")
        self.assertFalse(session.trust_env)
        self.assertEqual(session.proxies, {"http": proxy, "https": proxy})
        rediscover.assert_not_called()


if __name__ == "__main__":
    unittest.main()
