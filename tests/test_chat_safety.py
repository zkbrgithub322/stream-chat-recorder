"""Offline regression tests: no Twitch requests, recording processes or real archives."""

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import Mock, patch

from lib import chat_recorder as chat
from lib import chat_position_gui as position


def timestamp(value, prefix):
    return bytes((prefix << 4 | ((value >> 30) & 7) << 1 | 1,
                  (value >> 22) & 255, ((value >> 15) & 127) << 1 | 1,
                  (value >> 7) & 255, (value & 127) << 1 | 1))


def ts_fixture(pts, dts):
    pes = b"\x00\x00\x01\xe0\x00\x00\x80\xc0\x0a" + timestamp(pts, 3) + timestamp(dts, 1)
    first = b"\x47\x40\x00\x10" + pes
    null = b"\x47\x1f\xff\x10" + b"\xff" * 184
    return first.ljust(188, b"\xff") + null * 2


class ChatSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def recorder(self, name="capture.raw.jsonl"):
        with patch.dict(os.environ, {"STREAMCHATRECORDER_DATA_DIR": str(self.root)}):
            return chat.TwitchLiveChatRecorder("channel", str(self.root / name))

    def test_frozen_archive_lives_beside_executable(self):
        recorder = self.recorder()
        self.assertEqual(Path(recorder.backup_raw_log_path), self.root / "logs" / "raw_chats" / "capture.raw.jsonl")

    def test_multiline_websocket_and_duplicate_archive_path(self):
        recorder = self.recorder()
        recorder.backup_raw_log_path = recorder.raw_log_path
        sent = []

        class WebSocket:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def send_str(self, value):
                sent.append(value)

            async def receive(self):
                recorder.stop_requested.set()
                return types.SimpleNamespace(type=1, data="PING :test\r\n:u!u@u PRIVMSG #channel :first\r\n:v!v@v PRIVMSG #channel :second\r\n")

        class Session:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            def ws_connect(self, *args, **kwargs):
                return WebSocket()

        connector = Mock(return_value=object())
        fake = types.SimpleNamespace(TCPConnector=connector, ClientSession=Session,
                                     WSMsgType=types.SimpleNamespace(TEXT=1, CLOSED=2, CLOSING=3, ERROR=4))
        with patch.dict(sys.modules, {"aiohttp": fake}):
            asyncio.run(recorder._async_capture())
        records = [json.loads(line) for line in Path(recorder.raw_log_path).read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r["text"] for r in records if "text" in r], ["first", "second"])
        self.assertEqual(len(records), 4)
        self.assertEqual(recorder.messages_count, 2)
        self.assertIn("PONG :test", sent)
        connector.assert_called_once_with()

    def test_stop_interrupts_async_backoff(self):
        recorder = self.recorder()
        ready, stopped = threading.Event(), threading.Event()

        async def waiting():
            ready.set()
            try:
                await asyncio.sleep(30)
            finally:
                stopped.set()

        recorder._async_capture = waiting
        recorder.start()
        self.assertTrue(ready.wait(2))
        recorder.stop(timeout=2)
        self.assertFalse(recorder.thread.is_alive())
        self.assertTrue(stopped.is_set())

    def test_empty_segment_does_not_borrow_chat_from_another_part(self):
        raw, output = self.root / "chat.jsonl", self.root / "chat.json"
        raw.write_text(json.dumps({"command": "PRIVMSG", "sender": "user", "text": "later part",
                                  "local_time": 10000, "tags": {"id": "one"}}) + "\n", encoding="utf-8")
        with patch.object(chat, "get_7tv_zero_width_emotes", return_value=set()):
            result = chat.convert_raw_chat_to_td_json(str(raw), str(output), "channel", 1, 1000, 100, 0)
        self.assertIsNone(result)
        self.assertFalse(output.exists())

    def test_repair_uses_copy_and_preserves_original(self):
        source = self.root / "recording.mp4"  # yt-dlp can put MPEG-TS under .mp4.
        original = ts_fixture(900000, 0)
        source.write_bytes(original)
        repaired = chat.sanitize_mpegts_timestamps(str(source))
        self.addCleanup(lambda: os.path.exists(repaired) and repaired != str(source) and os.remove(repaired))
        self.assertNotEqual(repaired, str(source))
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(Path(repaired).read_bytes()[13:18], timestamp(0, 3))

    def test_non_ts_container_is_not_interpreted_as_pes(self):
        source = self.root / "recording.mp4"
        original = b"not MPEG TS" + ts_fixture(900000, 0)
        source.write_bytes(original)
        self.assertEqual(chat.sanitize_mpegts_timestamps(str(source)), str(source))
        self.assertEqual(source.read_bytes(), original)

    def test_pts_wrap_is_valid(self):
        source = self.root / "wrap.ts"
        source.write_bytes(ts_fixture(900, (1 << 33) - 900))
        self.assertEqual(chat.sanitize_mpegts_timestamps(str(source)), str(source))

    def test_marker_inside_packet_payload_is_not_a_pes_header(self):
        source = self.root / "payload.ts"
        original = bytearray(ts_fixture(900000, 0))
        original[1] = 0  # Not a payload-unit start.
        source.write_bytes(original)
        self.assertEqual(chat.sanitize_mpegts_timestamps(str(source)), str(source))
        self.assertEqual(source.read_bytes(), original)

    def test_failed_repair_copy_is_removed(self):
        source = self.root / "broken.ts"
        original = ts_fixture(900000, 0)
        source.write_bytes(original)
        with patch.object(chat.tempfile, "tempdir", self.tmp.name), patch.object(chat.shutil, "copyfile", side_effect=OSError("disk full")):
            self.assertEqual(chat.sanitize_mpegts_timestamps(str(source)), str(source))
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(list(self.root.glob("vodrecovery_timestamps_*")), [])

    def test_position_failed_serialization_preserves_previous_file(self):
        target = self.root / "positions.json"
        original = '{"another_channel": {"x": 20}}'
        target.write_text(original, encoding="utf-8")
        with patch.object(position, "get_positions_config_path", return_value=str(target)):
            with self.assertRaises(TypeError):
                position.save_chat_position("channel", {"x": object()})
        self.assertEqual(target.read_text(encoding="utf-8"), original)
        self.assertEqual(list(self.root.glob("chat_positions_*.tmp")), [])

    def test_position_save_keeps_other_streamers(self):
        target = self.root / "positions.json"
        target.write_text('{"another_channel": {"x": 20}}', encoding="utf-8")
        with patch.object(position, "get_positions_config_path", return_value=str(target)):
            position.save_chat_position("channel", {"x": 300})
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"another_channel": {"x": 20}, "channel": {"x": 300}})

    def test_position_save_does_not_overwrite_corrupt_configuration(self):
        target = self.root / "positions.json"
        target.write_text("{broken", encoding="utf-8")
        with patch.object(position, "get_positions_config_path", return_value=str(target)):
            with self.assertRaises(ValueError):
                position.save_chat_position("channel", {"x": 300})
        self.assertEqual(target.read_text(encoding="utf-8"), "{broken")


if __name__ == "__main__":
    unittest.main()
