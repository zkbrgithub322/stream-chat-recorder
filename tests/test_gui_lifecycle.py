"""Lifecycle and telemetry contract between the Python CLI and Qt view."""

from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from lib.launcher_recording import RecordingState, duration, format_bytes


class GuiLifecycleTests(unittest.TestCase):
    def test_duration_omits_leading_zero_until_two_digits(self):
        self.assertEqual(duration(0), "0:00")
        self.assertEqual(duration(5), "0:05")
        self.assertEqual(duration(105), "1:45")
        self.assertEqual(duration(599), "9:59")
        self.assertEqual(duration(600), "10:00")
        self.assertEqual(duration(4648), "1:17:28")
        self.assertEqual(duration(35999), "9:59:59")
        self.assertEqual(duration(36000), "10:00:00")
        self.assertEqual(duration(42148), "11:42:28")

    def test_format_bytes_transitions_to_gib_at_one_gigabyte(self):
        self.assertEqual(format_bytes(0), "ещё нет данных")
        self.assertEqual(format_bytes(1048576), "1.0 МиБ")
        self.assertEqual(format_bytes(524288000), "500.0 МиБ")
        self.assertEqual(format_bytes(1073741823), "1024.0 МиБ")
        self.assertEqual(format_bytes(1073741824), "1.00 ГиБ")
        self.assertEqual(format_bytes(2352458957), "2.19 ГиБ")
        self.assertEqual(format_bytes(10737418240), "10.00 ГиБ")

    def setUp(self):
        self.state = RecordingState("a" * 32, Path.cwd(), "waiting")

    def feed(self, *lines):
        for line in lines:
            self.state.consume(line)

    def test_offline_countdown_clears_network_error(self):
        self.feed("[NETWORK_ERROR] attempt=1 max_attempts=0 delay=10 part=1")
        self.assertIn("Сбой сети", self.state.presentation()[0])
        self.feed("[download] Remaining time until next attempt: 00:00:25")
        self.assertEqual(self.state.stage, "waiting")
        self.assertEqual(self.state.presentation(), ("Ожидание", "Ожидание эфира"))
        self.assertIsNone(self.state.recording_since)

    def test_typed_recording_clears_error(self):
        self.feed("[LIFECYCLE] state=network_error reason=transport_error has_media=0",
                  "[LIFECYCLE] state=recording reason=downloading has_media=1")
        self.assertEqual(self.state.presentation()[1], "Записываем эфир")
        self.assertTrue(self.state.has_media)

    def test_legacy_media_progress_starts_clock(self):
        self.feed("[download] Remaining time until next attempt: 00:00:20",
                  "frame= 1200 fps=60 size=312450kB time=00:00:59.20 bitrate=8540kbits/s speed=1.0x")
        self.assertEqual(self.state.stage, "recording")
        self.assertTrue(self.state.has_media)
        self.assertIsNotNone(self.state.recording_since)
        self.assertIn("1.0x", self.state.presentation()[1])

    def test_resumed_media_replaces_buffering(self):
        self.feed("[LIFECYCLE] state=recording reason=downloading has_media=1")
        self.state.last_media_at = time.monotonic() - 90
        self.assertIn("90 с", self.state.presentation()[1])
        self.feed("[LIFECYCLE] state=recording reason=downloading has_media=1")
        self.assertEqual(self.state.presentation()[1], "Записываем эфир")

    def test_destination_and_source_confirmation_do_not_claim_media(self):
        for line in ("[download] Destination: stream.mp4", "[LIFECYCLE] state=recording reason=source_confirmed has_media=0"):
            self.feed(line)
            self.assertEqual(self.state.stage, "checking")
            self.assertFalse(self.state.has_media)
            self.assertIsNone(self.state.recording_since)

    def test_watchdog_distinguishes_stall_from_network_failure(self):
        self.feed("[WATCHDOG_STALL] part=1 stall_seconds=35")
        self.assertEqual(self.state.stage, "stalled")
        self.feed("[LIFECYCLE] state=checking reason=media_stall has_media=1")
        self.assertEqual(self.state.presentation()[0], "Нет новых данных")
        self.feed("[LIFECYCLE] state=reconnecting reason=offline has_media=1")
        self.assertIn("Эфир завершён", self.state.presentation()[1])

    def test_buffered_media_does_not_undo_typed_stall(self):
        self.feed("[LIFECYCLE] state=recording reason=downloading has_media=1",
                  "[LIFECYCLE] state=checking reason=media_stall has_media=1",
                  "frame=1200 size=312450kB time=00:00:59.20 bitrate=8540kbits/s speed=1.0x",
                  "[download] 50.0% of 100MiB at 1.0MiB/s", "[download] Destination: part2.mp4")
        self.assertEqual((self.state.stage, self.state.reason), ("checking", "media_stall"))

    def test_typed_network_error_requires_typed_recording(self):
        self.feed("[LIFECYCLE] state=network_error reason=transport_error has_media=1",
                  "frame=1200 size=312450kB", "[download] 50.0% of 100MiB at 1.0MiB/s")
        self.assertEqual(self.state.stage, "network_error")
        self.feed("[LIFECYCLE] state=recording reason=downloading has_media=1")
        self.assertEqual(self.state.stage, "recording")

    def test_offline_after_recorded_part_keeps_media_and_reconnect_timer(self):
        self.feed("[LIFECYCLE] state=recording reason=downloading has_media=1",
                  "[twitch] The channel is not currently live",
                  "[RECONNECT_CHECK] remaining=300 budget=3600 reason=short_stream")
        self.assertEqual(self.state.stage, "reconnecting")
        self.assertTrue(self.state.has_media)
        self.assertIsNotNone(self.state.reconnect_until)

    def test_stopping_is_not_reverted_by_late_output(self):
        self.state.stop_requested = True
        self.state.transition("stopping")
        self.feed("[download] Remaining time until next attempt: 00:00:20",
                  "[LIFECYCLE] state=waiting reason=offline has_media=0", "frame=1 size=10kB")
        self.assertEqual(self.state.stage, "stopping")
        self.state.finish(0)
        self.assertEqual(self.state.stage, "cancelled")

    def test_ffmpeg_progress_does_not_undo_finalization_or_compositing(self):
        for stage in ("finalizing", "compositing"):
            with self.subTest(stage=stage):
                self.state.transition(stage)
                self.feed("frame=1200 size=10000kB", "[download] Destination: another.mp4")
                self.assertEqual(self.state.stage, stage)
        self.feed("[2/2] Compositing: [===] 34.2% | 00:50 / 02:25 | 2.0x")
        self.assertEqual(self.state.progress, 34.2)
        self.assertNotIn("%", self.state.presentation()[1])

    def test_terminal_stage_survives_successful_exit(self):
        for state, has_media in (("ended", 1), ("cancelled", 0), ("incomplete", 1)):
            with self.subTest(state=state):
                self.setUp()
                self.feed(f"[LIFECYCLE] state={state} reason=completed has_media={has_media}")
                self.state.finish(0)
                self.assertEqual(self.state.stage, state)
                self.assertFalse(self.state.active)

    def test_finished_recording_reports_chat_outcome(self):
        for stage, reason, badge, detail in (
            ("incomplete", "chat_processing_failed", "Частично",
             "Исходное видео сохранено. Не удалось наложить чат. Подробности в логе."),
            ("ended", "chat_empty", "Завершено",
             "Исходное видео сохранено. За время записи не найдено сообщений для наложения."),
        ):
            with self.subTest(reason=reason):
                self.setUp()
                self.feed(f"[LIFECYCLE] state={stage} reason={reason} has_media=1")
                self.state.finish(0)
                self.assertEqual((self.state.stage, self.state.reason), (stage, reason))
                self.assertEqual(self.state.presentation(), (badge, detail))
                self.assertTrue(self.state.has_media)

    def test_log_activity_does_not_refresh_media_or_chat_telemetry(self):
        self.feed("[LIFECYCLE] state=recording reason=downloading has_media=1",
                  "[VIDEO_STATUS] part=1 bytes=1048576 age=55 free=1073741824",
                  "[CHAT_STATUS] state=connected saved=0 archive=ready")
        last_media = self.state.last_media_at
        self.feed("unrelated output")
        self.assertEqual(self.state.last_media_at, last_media)
        self.assertIn("без роста 55 с", self.state.telemetry())
        self.assertIn("подключён · сохранено 0", self.state.telemetry())
        self.assertNotIn("[VIDEO_STATUS]", "\n".join(self.state.log))

    def test_segment_urls_are_logged_without_scanning_for_status_fields(self):
        self.feed("[LIFECYCLE] state=recording reason=downloading has_media=1")
        segment = f"[https @ 0x123] Opening 'https://example.test/segment/{'a' * 1600}.ts' for reading"
        with patch("lib.launcher_recording.FIELDS") as status_fields:
            self.feed(segment)
            status_fields.findall.assert_not_called()
        self.assertEqual(self.state.log[-1], segment)
        self.assertEqual(self.state.stage, "recording")

    def test_saved_chat_output_preferred_over_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.state.directory = Path(tmp)
            original = Path(tmp) / "эфир.mp4"
            result = Path(tmp) / "эфир_with_chat.mp4"
            original.touch()
            result.touch()
            self.feed(f"Live recording saved to {original}",
                      f"Successfully saved video with chat: {result.name}")
            self.assertEqual(self.state.saved_file, str(result))
