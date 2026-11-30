import os
"""Chat clock regressions using archived-like JSONL and no network requests."""
import asyncio
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

from lib import chat_recorder as chat


class ChatTimelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)

    def convert(self, records, start=1000.0, duration=20.0, delay=0.0, **kwargs):
        raw = self.directory / "raw.jsonl"
        output = self.directory / "converted.json"
        raw.write_text("\n".join(json.dumps(rec) for rec in records) + "\n", encoding="utf-8")
        digest = hashlib.sha256(raw.read_bytes()).digest()
        with patch.object(chat, "get_7tv_zero_width_emotes", return_value=set()):
            result = chat.convert_raw_chat_to_td_json(str(raw), str(output), "channel", 1,
                                                       start, duration, delay, **kwargs)
        self.assertEqual(hashlib.sha256(raw.read_bytes()).digest(), digest)
        return json.loads(output.read_text(encoding="utf-8"))["comments"] if result else []

    @staticmethod
    def message(identifier, timestamp=None, local_time=1005.0, **extra):
        tags = {"id": identifier}
        if timestamp is not None:
            tags["tmi-sent-ts"] = timestamp
        return dict(command="PRIVMSG", sender="user", text=identifier, tags=tags,
                    local_time=local_time, **extra)

    def test_delayed_delivery_uses_server_time_not_receipt(self):
        comments = self.convert([self.message("delayed", "1005000", local_time=1040.0)],
                                strict_duration=True)
        self.assertEqual([c["content_offset_seconds"] for c in comments], [5.0])

    def test_capture_monotonic_survives_local_clock_step(self):
        records = [
            {"event": "CONNECTED", "capture_id": "capture-a", "session_id": "session-a",
             "clock_origin": {"wall_time": 1000.0, "monotonic_time": 100.0}},
            self.message("before", local_time=1004.0, local_monotonic=104.0,
                         capture_id="capture-a", session_id="session-a"),
            self.message("after-step", local_time=4605.0, local_monotonic=105.0,
                         capture_id="capture-a", session_id="session-a"),
        ]
        comments = self.convert(records, strict_duration=True, session_id="session-a")
        self.assertEqual([c["content_offset_seconds"] for c in comments], [4.0, 5.0])

    def test_restarted_capture_shares_session_clock_after_wall_clock_step(self):
        origin = {"wall_time": 1000.0, "monotonic_time": 100.0}
        with patch.dict(os.environ, {"STREAMCHATRECORDER_DATA_DIR": str(self.directory)}):
            first = chat.TwitchLiveChatRecorder("channel", str(self.directory / "first.jsonl"),
                                              session_id="session", clock_origin=origin)
            restarted = chat.TwitchLiveChatRecorder("channel", str(self.directory / "second.jsonl"),
                                                  session_id="session", clock_origin=origin)
        # The caller cannot mutate the stored origin after construction.
        origin["wall_time"] = 9000.0
        with patch.object(chat.threading, "Thread"), patch.object(chat.time, "time", return_value=1004.0), \
             patch.object(chat.time, "monotonic", return_value=104.0):
            first.start()
        with patch.object(chat.threading, "Thread"), patch.object(chat.time, "time", return_value=4605.0), \
             patch.object(chat.time, "monotonic", return_value=105.0):
            restarted.start()
        self.assertNotEqual(first.capture_id, restarted.capture_id)
        self.assertEqual(first._clock_origin, restarted._clock_origin)
        self.assertEqual(restarted.start_wall_time, 4605.0)
        records = [
            {"event": "CONNECTED", "capture_id": first.capture_id,
             "clock_origin": first._clock_origin, "session_id": "session"},
            self.message("before", local_time=1004.0, local_monotonic=104.0,
                         capture_id=first.capture_id, session_id="session"),
            {"event": "CONNECTED", "capture_id": restarted.capture_id,
             "clock_origin": restarted._clock_origin, "session_id": "session"},
            self.message("after-restart", local_time=4605.0, local_monotonic=105.0,
                         capture_id=restarted.capture_id, session_id="session"),
        ]
        comments = self.convert(records, strict_duration=True, session_id="session")
        self.assertEqual([c["content_offset_seconds"] for c in comments], [4.0, 5.0])

    def test_shared_clock_origin_is_validated(self):
        for origin in ([], {}, {"wall_time": float("nan"), "monotonic_time": 100.0},
                       {"wall_time": 1000.0, "monotonic_time": True}):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                chat.TwitchLiveChatRecorder("channel", str(self.directory / "invalid.jsonl"),
                                           clock_origin=origin)

    def test_server_time_is_never_rewritten_by_capture_clock(self):
        record = self.message("server", "1005000", local_time=4000.0,
                              local_monotonic=150.0, capture_id="capture-a")
        timestamp, source = chat.resolve_raw_message_time(record, {
            "capture-a": {"wall_time": 1000.0, "monotonic_time": 100.0}})
        self.assertEqual((timestamp, source), (1005.0, "twitch_server"))

    def test_legacy_local_time_and_invalid_server_tag_still_work(self):
        comments = self.convert([self.message("legacy", local_time="1004.5"),
                                 self.message("bad-server", "invalid", local_time=1006.0)])
        self.assertEqual([c["content_offset_seconds"] for c in comments], [4.5, 6.0])

    def test_invalid_server_numbers_fall_back_to_valid_receipt(self):
        for value in (0, -1, 1005.5, True, float("nan"), float("inf")):
            with self.subTest(value=value):
                self.assertEqual(chat.resolve_raw_message_time(self.message("message", value)),
                                 (1005.0, "local_wall"))

    def test_malformed_timestamps_and_non_object_records_are_skipped(self):
        records = [None, [], "text", {"command": "PRIVMSG", "tags": None},
                   self.message("nan", local_time=float("nan")),
                   self.message("inf", float("inf"), local_time=float("inf")),
                   self.message("out-of-range", "999999999999999999999999999999", local_time="broken"),
                   self.message("valid", "1005000")]
        comments = self.convert(records, strict_duration=True)
        self.assertEqual([c["_id"] for c in comments], ["valid"])

    def test_monotonic_origin_is_bound_to_its_capture(self):
        records = [
            {"event": "CONNECTED", "capture_id": "first",
             "clock_origin": {"wall_time": 5000.0, "monotonic_time": 100.0}},
            self.message("different-capture", local_time=1007.0, local_monotonic=107.0,
                         capture_id="second")]
        comments = self.convert(records, strict_duration=True)
        self.assertEqual([c["content_offset_seconds"] for c in comments], [7.0])

    def test_strict_interval_does_not_include_next_part_or_end_boundary(self):
        records = [self.message("inside", local_time=1019.9),
                   self.message("boundary", local_time=1020.0),
                   self.message("next-part", local_time=1025.0)]
        self.assertEqual([c["_id"] for c in self.convert(records, strict_duration=True)], ["inside"])
        self.assertEqual([c["_id"] for c in self.convert(records)], ["inside", "boundary", "next-part"])

    def test_delay_remains_explicit_and_zero_is_respected(self):
        record = self.message("reaction", "1010000")
        self.assertEqual(self.convert([record], delay=0)[0]["content_offset_seconds"], 10.0)
        self.assertEqual(self.convert([record], delay=3.0)[0]["content_offset_seconds"], 7.0)

    def test_session_filter_ignores_other_session_but_keeps_legacy(self):
        records = [self.message("ours", session_id="ours"),
                   self.message("other", session_id="other"), self.message("legacy")]
        self.assertEqual([c["_id"] for c in self.convert(records, session_id="ours")], ["ours", "legacy"])

    def test_empty_interval_never_shifts_messages_into_video(self):
        self.assertEqual(self.convert([self.message("later", "2000000")], strict_duration=True), [])

    def test_locally_estimated_video_uses_consistent_chat_clock_pairs(self):
        server_start = 100000.0
        for bias in (-43200.0, 43200.0):
            with self.subTest(bias=bias):
                start = server_start + bias
                origin = {"wall_time": start, "monotonic_time": 100.0}
                messages = [
                    self.message(str(second), str(int((server_start + second) * 1000)),
                                 local_monotonic=100.25 + second, session_id="ours")
                    for second in (2, 4, 6, 8, 10, 12, 30)
                ]
                options = {"strict_duration": True, "session_id": "ours"}
                self.assertEqual(self.convert(messages, start=start, **options), [])
                comments = self.convert(messages, start=start, local_clock_origin=origin, **options)
                self.assertEqual([c["_id"] for c in comments], ["2", "4", "6", "8", "10", "12"])
                self.assertEqual([c["content_offset_seconds"] for c in comments],
                                 [2.25, 4.25, 6.25, 8.25, 10.25, 12.25])
                self.assertEqual(self.convert(messages[:4], start=start, local_clock_origin=origin, **options), [])
                self.assertEqual(len(self.convert(messages, start=server_start, **options)), 6)

    def test_recorder_writes_clock_evidence_and_session_reference(self):
        with patch.dict(os.environ, {"STREAMCHATRECORDER_DATA_DIR": str(self.directory)}):
            recorder = chat.TwitchLiveChatRecorder("channel", str(self.directory / "capture.jsonl"),
                                                  session_id="session-123")
        recorder.backup_raw_log_path = recorder.raw_log_path

        class WebSocket:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def send_str(self, value):
                pass

            async def receive(self):
                recorder.stop_requested.set()
                return types.SimpleNamespace(type=1, data=":u!u@u PRIVMSG #channel :message\r\n")

        class Session:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            def ws_connect(self, *args, **kwargs):
                return WebSocket()

        fake = types.SimpleNamespace(TCPConnector=Mock(return_value=object()), ClientSession=Session,
                                     WSMsgType=types.SimpleNamespace(TEXT=1, CLOSED=2, CLOSING=3, ERROR=4))
        with patch.dict(sys.modules, {"aiohttp": fake}):
            asyncio.run(recorder._async_capture())
        records = [json.loads(line) for line in Path(recorder.raw_log_path).read_text(encoding="utf-8").splitlines()]
        connected, message, stopped = records
        self.assertIn("clock_origin", connected)
        self.assertEqual(message["session_id"], "session-123")
        self.assertEqual(message["capture_id"], connected["capture_id"])
        self.assertGreaterEqual(message["local_monotonic"], connected["clock_origin"]["monotonic_time"])
        timestamp, source = chat.resolve_raw_message_time(message, {
            connected["capture_id"]: connected["clock_origin"]})
        self.assertEqual(source, "capture_monotonic")
        self.assertIsNotNone(timestamp)


if __name__ == "__main__":
    unittest.main()
