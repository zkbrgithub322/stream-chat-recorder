"""Presentation of session rows independently of the Qt engine."""

import unittest

from lib.session_recovery_gui import present_session


class SessionRecoveryGuiTests(unittest.TestCase):
    def test_processing_row_is_disabled_by_its_uuid(self):
        row = {"session_id": "second", "channel": "alice", "can_retry": True, "state": "retry"}
        self.assertTrue(present_session(row)["can_retry"])
        running = present_session(row, processing=True)
        self.assertEqual(running["session_id"], "second")
        self.assertEqual(running["stateLabel"], "Обработка")
        self.assertFalse(running["can_retry"])

    def test_details_expose_missing_part_and_latest_recovery_error(self):
        text = present_session({
            "session_id": "second", "state": "retry",
            "recovery": {"error": "Обработка завершилась частично"},
            "segments": [
                {"path": "original.mp4", "media_path": "original.mp4.part", "available": True,
                 "status": "media_stall", "returncode": 1,
                 "recovery": {"output_path": "processed.mp4", "error": "Сбой рендера"}},
                {"path": "missing.mp4", "available": False, "status": "completed"},
            ],
        })["details"]
        for evidence in ("UUID  second", "original.mp4.part", "Видео перестало поступать",
                         "код выхода 1", "processed.mp4", "Сбой рендера", "missing.mp4",
                         "файл недоступен", "Обработка завершилась частично"):
            self.assertIn(evidence, text)
