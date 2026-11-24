"""Offline transition tests for saved streamer notifications."""

import unittest

from lib.live_alerts import LiveAlertTracker


class LiveAlertTests(unittest.TestCase):
    def setUp(self):
        self.tracker = LiveAlertTracker()
        self.tracker.set_channels(["saved"])
        self.live = {"login": "saved", "is_live": True, "title": "New broadcast"}
        self.offline = {"login": "saved", "is_live": False}

    def test_initial_live_is_quiet_and_next_start_alerts_once(self):
        self.assertEqual(self.tracker.observe({"saved": self.live}), [])
        self.assertEqual(self.tracker.observe({"saved": self.offline}), [])
        self.assertEqual(self.tracker.observe({"saved": self.live}), [self.live])
        self.assertEqual(self.tracker.observe({"saved": self.live}), [])

    def test_unknown_does_not_create_or_erase_offline_transition(self):
        self.tracker.observe({"saved": self.offline})
        self.tracker.observe({})
        self.tracker.observe({"saved": {"is_live": None}})
        self.assertEqual(self.tracker.observe({"saved": self.live}), [self.live])
        self.tracker.observe({"saved": {}})
        self.assertEqual(self.tracker.observe({"saved": self.live}), [])

    def test_changes_to_saved_list_preserve_existing_channels(self):
        self.tracker.observe({"saved": self.offline})
        self.tracker.set_channels(["new", "saved"])
        new_live = {"login": "new", "is_live": True}
        self.assertEqual(self.tracker.observe({"new": new_live, "saved": self.live}), [self.live])

    def test_removed_channels_ignore_inflight_updates_and_reset_on_readd(self):
        self.tracker.observe({"saved": self.offline})
        self.tracker.set_channels([])
        self.assertEqual(self.tracker.observe({"saved": self.live}), [])
        self.tracker.set_channels(["saved"])
        self.assertEqual(self.tracker.observe({"saved": self.live}), [])

    def test_broadcast_restart_between_polls_alerts_once(self):
        previous = {**self.live, "stream_id": "123"}
        restarted = {**self.live, "stream_id": "456"}
        self.assertEqual(self.tracker.observe({"saved": previous}), [])
        self.assertEqual(self.tracker.observe({"saved": self.live}), [])
        self.assertEqual(self.tracker.observe({"saved": restarted}), [restarted])
        self.assertEqual(self.tracker.observe({"saved": restarted}), [])
        self.assertEqual(self.tracker.observe({"saved": self.offline}), [])
        self.assertEqual(self.tracker.observe({"saved": restarted}), [restarted])
