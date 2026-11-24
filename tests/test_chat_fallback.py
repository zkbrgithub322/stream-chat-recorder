import os
"""Offline proxy/direct transitions using fake WebSockets and temporary archives."""

import asyncio
import inspect
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch

from lib import chat_recorder as chat


TEXT, CLOSED, CLOSING, ERROR = 1, 2, 3, 4
PROXY = "http://127.0.0.1:19999"
ORIGIN = {"wall_time": 1700000000.0, "monotonic_time": 100.0}
STOP = object()


class FakeNetwork:
    def __init__(self, recorder, attempts):
        self.recorder = recorder
        self.scripts = list(attempts)
        self.proxies = []
        self.session_options = []
        self.sent = []
        self.websocket_options = []

    def module(self):
        network = self

        class WebSocket:
            def __init__(self, script):
                self.script = script

            async def __aenter__(self):
                if isinstance(self.script, Exception):
                    raise self.script
                if callable(self.script):
                    outcome = self.script()
                    if inspect.isawaitable(outcome):
                        await outcome
                self.actions = list(self.script)
                return self

            async def __aexit__(self, *args):
                pass

            async def send_str(self, text):
                network.sent.append(text)

            async def receive(self):
                if not self.actions:
                    raise AssertionError("Unexpected extra receive in test scenario")
                action = self.actions.pop(0)
                if callable(action):
                    action = action()
                    if inspect.isawaitable(action):
                        action = await action
                if action is STOP:
                    network.recorder.stop_requested.set()
                    action = CLOSED
                if isinstance(action, Exception):
                    raise action
                return types.SimpleNamespace(type=TEXT, data=action) if isinstance(action, str) else types.SimpleNamespace(type=action)

        class Session:
            def __init__(self, **kwargs):
                network.session_options.append(kwargs)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            def ws_connect(self, url, **kwargs):
                network.proxies.append(kwargs["proxy"])
                network.websocket_options.append(kwargs)
                if not network.scripts:
                    network.recorder.stop_requested.set()
                    raise AssertionError("Unexpected extra connection in test scenario")
                return WebSocket(network.scripts.pop(0))

        return types.SimpleNamespace(TCPConnector=Mock(return_value=object()), ClientSession=Session,
                                     WSMsgType=types.SimpleNamespace(TEXT=TEXT, CLOSED=CLOSED, CLOSING=CLOSING, ERROR=ERROR))


class ChatFallbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)

    def recorder(self, proxy=("127.0.0.1", 19999), *, status_callback=None):
        with patch.dict(os.environ, {"STREAMCHATRECORDER_DATA_DIR": str(self.directory)}):
            return chat.TwitchLiveChatRecorder("unit", str(self.directory / "capture.jsonl"),
                                              proxy=proxy, session_id="session", clock_origin=ORIGIN,
                                              status_callback=status_callback)

    def run_scenario(self, recorder, attempts):
        network = FakeNetwork(recorder, attempts)
        recorder._wait_for_retry = AsyncMock()
        with patch.dict(sys.modules, {"aiohttp": network.module()}):
            asyncio.run(recorder._async_capture())
        return network, [call.args[0] for call in recorder._wait_for_retry.await_args_list]

    def records(self, recorder):
        return [json.loads(line) for line in Path(recorder.raw_log_path).read_text(encoding="utf-8").splitlines()]

    def test_handshake_failures_switch_fourth_attempt_to_direct(self):
        recorder = self.recorder()
        network, delays = self.run_scenario(recorder, [OSError("connect failed") for _ in range(3)] + [[STOP]])
        self.assertEqual(network.proxies, [PROXY, PROXY, PROXY, None])
        self.assertEqual(delays, [2, 4])
        self.assertTrue(all(options["trust_env"] is False for options in network.session_options))
        self.assertTrue(all(options["timeout"] <= 1 for options in network.websocket_options))
        self.assertEqual(sum(r.get("event") == "DISCONNECT" for r in self.records(recorder)), 3)

    def test_closed_error_and_closing_after_upgrade_count_as_failures(self):
        for kind in (CLOSED, CLOSING, ERROR):
            with self.subTest(kind=kind):
                recorder = self.recorder()
                network, delays = self.run_scenario(recorder, [[kind], [kind], [kind], [STOP]])
                self.assertEqual(network.proxies, [PROXY, PROXY, PROXY, None])
                self.assertEqual(delays, [2, 4], "failed connections must not spin without backoff")

    def test_direct_connection_failures_also_back_off(self):
        recorder = self.recorder(proxy=None)
        network, delays = self.run_scenario(recorder, [[ERROR], [CLOSED], [STOP]])
        self.assertEqual(network.proxies, [None, None, None])
        self.assertEqual(delays, [2, 4])

    def test_real_irc_success_resets_previous_failures(self):
        acknowledgements = [":u!u@u JOIN #unit\r\n", ":tmi.twitch.tv 366 justinfan123 #unit :End of /NAMES list\r\n",
                            ":u!u@u PRIVMSG #unit :a real chat message\r\n"]
        for acknowledgement in acknowledgements:
            with self.subTest(acknowledgement=acknowledgement):
                recorder = self.recorder()
                network, delays = self.run_scenario(recorder, [OSError("connect failed"), OSError("connect failed"),
                                                              [acknowledgement, ERROR], [ERROR], [ERROR], [STOP]])
                self.assertEqual(network.proxies, [PROXY] * 5 + [None])
                self.assertEqual(delays, [2, 4, 2, 4])

    def test_long_lived_quiet_connection_resets_previous_failures(self):
        recorder = self.recorder()
        clock = {"mono": 100.0}

        def stable_then_error():
            clock["mono"] += 31
            return ERROR

        local_clock = types.SimpleNamespace(time=time.time, monotonic=lambda: clock["mono"])
        with patch.object(chat, "time", local_clock):
            network, delays = self.run_scenario(recorder, [OSError("connect failed"), OSError("connect failed"),
                                                          [stable_then_error], [ERROR], [ERROR], [STOP]])
        self.assertEqual(network.proxies, [PROXY] * 5 + [None])
        self.assertEqual(delays, [2, 4, 2, 4])

    def test_requested_direct_transition_preserves_archives_and_capture_identity(self):
        recorder = self.recorder()
        prefix = '{"event": "EXISTING", "unique": "keep me"}\n'
        for path in (recorder.raw_log_path, recorder.backup_raw_log_path):
            Path(path).write_bytes(prefix.encode("utf-8"))
        capture_id = recorder.capture_id

        def request_direct_with_pending_frame():
            recorder.request_direct_mode()
            return ":u!u@u PRIVMSG #unit :received before route changed\r\n"

        network, delays = self.run_scenario(recorder, [[":u!u@u PRIVMSG #unit :before\r\n", request_direct_with_pending_frame],
                                                      [":u!u@u PRIVMSG #unit :after\r\n", STOP]])
        self.assertEqual(network.proxies, [PROXY, None])
        self.assertEqual(delays, [], "an intentional route change must not be treated as a failure")
        primary = Path(recorder.raw_log_path).read_bytes()
        self.assertTrue(primary.startswith(prefix.encode("utf-8")))
        self.assertEqual(primary, Path(recorder.backup_raw_log_path).read_bytes())
        records = self.records(recorder)
        self.assertEqual([r["text"] for r in records if r.get("command") == "PRIVMSG"],
                         ["before", "received before route changed", "after"])
        connected = [r for r in records if r.get("event") == "CONNECTED"]
        self.assertEqual([r["connection_mode"] for r in connected], ["proxy", "direct"])
        self.assertTrue(all(r["capture_id"] == capture_id and r["clock_origin"] == ORIGIN for r in connected))
        self.assertFalse(any(r.get("event") == "DISCONNECT" for r in records))

    def test_direct_request_before_start_avoids_proxy_immediately(self):
        recorder = self.recorder()
        recorder.request_direct_mode()
        recorder.request_direct_mode()  # Idempotent.
        network, delays = self.run_scenario(recorder, [[STOP]])
        self.assertEqual(network.proxies, [None])
        self.assertEqual(delays, [])

    def test_status_reports_confirmed_quiet_chat_and_reconnecting(self):
        statuses = []
        recorder = self.recorder(status_callback=lambda *status: statuses.append(status))

        def acknowledge_join():
            self.assertEqual(statuses[-1], ("connecting", 0, "ok"))
            return ":tmi.twitch.tv 366 justinfan12345 #unit :End of /NAMES list\r\n"

        def check_quiet_room():
            self.assertEqual(statuses[-1], ("connected", 0, "ok"))
            return CLOSED

        with patch.object(chat.random, "randint", return_value=12345):
            self.run_scenario(recorder, [[":someone!u@u JOIN #unit\r\n", acknowledge_join, check_quiet_room], [STOP]])

        self.assertEqual(statuses, [("connecting", 0, "ok"), ("connected", 0, "ok"),
                                    ("reconnecting", 0, "ok"), ("stopped", 0, "ok")])

    def test_status_counts_only_successful_chat_archive_writes(self):
        statuses = []
        recorder = self.recorder(status_callback=lambda *status: statuses.append(status))
        real_open = open

        def open_archive(path, *args, **kwargs):
            stream = real_open(path, *args, **kwargs)
            wrapper = Mock(wraps=stream, name="archive")
            wrapper.name = stream.name

            def write(line):
                message = json.loads(line)
                if message.get("text") == "unsaved" or (
                        path == recorder.raw_log_path and message.get("text") == "backup only"):
                    raise OSError("test archive write failed")
                return stream.write(line)

            wrapper.write.side_effect = write
            return wrapper

        with patch.object(chat, "open", side_effect=open_archive, create=True), self.assertLogs(chat.logger, "ERROR"):
            self.run_scenario(recorder, [[":u!u@u PRIVMSG #unit :both\r\n",
                                          ":u!u@u PRIVMSG #unit :backup only\r\n",
                                          ":u!u@u PRIVMSG #unit :unsaved\r\n", STOP]])

        self.assertIn(("connected", 2, "unavailable"), statuses)
        self.assertEqual(statuses[-1], ("stopped", 2, "unavailable"))
        self.assertEqual(recorder.messages_count, 3)
        self.assertEqual(recorder.saved_messages_count, 2)
        self.assertEqual([record["text"] for record in self.records(recorder) if "text" in record], ["both"])

    def test_direct_request_from_other_thread_wakes_retry_delay(self):
        recorder = self.recorder()
        network = FakeNetwork(recorder, [OSError("proxy down"), [STOP]])

        async def scenario():
            entered = asyncio.Event()
            original = recorder._wait_for_retry

            async def wait(seconds, using_proxy=False):
                entered.set()
                await original(30, using_proxy=using_proxy)

            recorder._wait_for_retry = wait
            task = asyncio.create_task(recorder._async_capture())
            await asyncio.wait_for(entered.wait(), timeout=1)
            requester = threading.Thread(target=recorder.request_direct_mode)
            requester.start()
            requester.join(timeout=1)
            await asyncio.wait_for(task, timeout=1)

        with patch.dict(sys.modules, {"aiohttp": network.module()}):
            asyncio.run(scenario())
        self.assertEqual(network.proxies, [PROXY, None])

    def test_normal_stop_is_not_counted_as_failed_connection(self):
        recorder = self.recorder()
        network, delays = self.run_scenario(recorder, [[STOP]])
        self.assertEqual(network.proxies, [PROXY])
        self.assertEqual(delays, [])
        self.assertFalse(any(r.get("event") == "DISCONNECT" for r in self.records(recorder)))

    def test_direct_request_interrupts_stuck_proxy_handshake(self):
        recorder = self.recorder()

        async def scenario():
            entered = asyncio.Event()

            async def blocked_handshake():
                entered.set()
                await asyncio.Future()

            network = FakeNetwork(recorder, [blocked_handshake, [STOP]])
            with patch.dict(sys.modules, {"aiohttp": network.module()}):
                task = asyncio.create_task(recorder._async_capture())
                await asyncio.wait_for(entered.wait(), timeout=1)
                requester = threading.Thread(target=recorder.request_direct_mode)
                requester.start()
                requester.join(timeout=1)
                await asyncio.wait_for(task, timeout=1)
            return network

        network = asyncio.run(scenario())
        self.assertEqual(network.proxies, [PROXY, None])
        self.assertFalse(any(r.get("event") == "DISCONNECT" for r in self.records(recorder)))
        self.assertEqual(self.records(recorder)[-1]["event"], "STOPPED")

    def test_direct_request_observed_after_idle_receive_timeout(self):
        recorder = self.recorder()

        async def idle_receive():
            recorder.request_direct_mode()
            raise asyncio.TimeoutError()

        network, delays = self.run_scenario(recorder, [[idle_receive], [STOP]])
        self.assertEqual(network.proxies, [PROXY, None])
        self.assertEqual(delays, [])

    def test_stop_cancels_retry_wait_without_waiting_thirty_seconds(self):
        recorder = self.recorder()
        network = FakeNetwork(recorder, [OSError("proxy down")])
        entered = threading.Event()
        original = recorder._wait_for_retry

        async def wait(seconds, using_proxy=False):
            entered.set()
            await original(30, using_proxy=using_proxy)

        recorder._wait_for_retry = wait
        with patch.dict(sys.modules, {"aiohttp": network.module()}):
            recorder.start()
            try:
                self.assertTrue(entered.wait(timeout=2))
            finally:
                recorder.stop(timeout=2)
        self.assertFalse(recorder.thread.is_alive())
        self.assertEqual(network.proxies, [PROXY])
        self.assertEqual(self.records(recorder)[-1]["event"], "STOPPED")


if __name__ == "__main__":
    unittest.main()
