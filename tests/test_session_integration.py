"""Offline recorder/journal integration: fake downloader, real durable session."""
import ast
import io
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from datetime import datetime
from unittest.mock import Mock, patch

from lib import recording_runtime
from lib import recording_sessions
from lib import connection_policy
from lib.app_paths import CHAT_RENDERING_TOOLS
from lib.cli_output import ParentProcessMonitor, is_broken_pipe_error
from lib.i18n import tr
from lib.recording_session import RecordingSession, load_session


ROOT = Path(__file__).resolve().parents[1]
BASE_UTC = 1_700_000_000.0


def core_functions(names, **extra):
    names = set(names)
    if names & {"run_yt_dlp_with_retry", "wait_for_reconnect_and_record"}:
        names.add("stop_recording_process")
        names.add("emit_recording_lifecycle")
        names.add("strip_wait_for_video_flag")
    source = ROOT / "stream_chat_recorder.py"
    tree = ast.parse(source.read_text(encoding="utf-8-sig"))
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    namespace = dict(os=os, re=re, subprocess=subprocess, tempfile=tempfile, time=time,
                     sys=sys, json=json, threading=threading, datetime=datetime,
                     SimpleNamespace=types.SimpleNamespace, recording_runtime=recording_runtime,
                     connection_policy=connection_policy, tr=tr, DEFAULT_CHAT_DELAY_SECONDS=8.0,
                     CHAT_RENDERING_TOOLS=CHAT_RENDERING_TOOLS, _prepare_tools=lambda names: None,
                     probe_recording_live_status=lambda *a, **k: "unknown",
                     finalize_part_file=lambda path: path if path and Path(path).is_file() else None,
                     ParentProcessMonitor=ParentProcessMonitor,
                     is_broken_pipe_error=is_broken_pipe_error,
                     logger=logging.getLogger("test.session_integration"))
    namespace.update(extra)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), namespace)
    return namespace


class Clock:
    def __init__(self):
        self.wall, self.mono = BASE_UTC, 100.0

    def advance(self, seconds):
        self.wall += seconds
        self.mono += seconds


class DummySourceProbe:
    """Return source evidence without resolving/fetching any private URL."""
    def __init__(self, output_path, **kwargs):
        self.output_path = output_path

    def observe_log_line(self, line):
        return "__VODRECOVERY_SOURCE__" in line

    def finish(self, **kwargs):
        return {"video_start_utc": BASE_UTC + (200 if "part2" in self.output_path else 0),
                "method": "hls_pdt_packet_match", "uncertainty_seconds": 0.25}


class ScriptedProcess:
    def __init__(self, actions, returncode):
        self.actions = iter(actions)
        self.expected_returncode = returncode
        self.returncode = None
        self.reader_done = threading.Event()
        self.stdout = types.SimpleNamespace(readline=self.readline, close=lambda: None)

    def readline(self):
        try:
            action, line = next(self.actions)
        except StopIteration:
            self.reader_done.set()
            return ""
        action()
        return line

    def poll(self):
        if self.reader_done.is_set():
            self.returncode = self.expected_returncode
        return self.returncode

    def wait(self, **kwargs):
        if not self.reader_done.wait(3):
            raise AssertionError("downloader output was not drained")
        self.returncode = self.expected_returncode
        return self.returncode


class SessionIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.clock = Clock()

    def runtime(self, output):
        runtime = recording_runtime.RecordingRuntime("offline_unit_test", str(output),
                                                      directory=self.directory / "sessions")
        runtime.session = RecordingSession("offline_unit_test", str(output),
            directory=self.directory / "sessions", clock=lambda: self.clock.wall,
            monotonic=lambda: self.clock.mono)
        return runtime

    def test_wait_network_retry_and_part1_rename_keep_timing_and_hide_source_url(self):
        output = self.directory / "stream.mp4"
        runtime = self.runtime(output)
        commands = []

        def popen(command, **kwargs):
            commands.append(command)
            destination = Path(command[command.index("-o") + 1])
            first = len(commands) == 1

            def waiting():
                self.clock.advance(7200 if first else 30)
                self.assertFalse(destination.exists())

            def progress():
                self.clock.advance(5)
                destination.write_bytes(b"recorded-media" * 200)

            actions = [
                (waiting, "[download] Waiting for live stream\n"),
                (lambda: None, '__VODRECOVERY_SOURCE__"https://secret.invalid/live.m3u8?token=DO_NOT_LOG"\n'),
                (progress, "frame=150 time=00:00:05.00\n")]
            if first:
                actions.append((lambda: None, "ERROR: Connection reset by peer\n"))
            return ScriptedProcess(actions, 1 if first else 0)

        names = {"run_yt_dlp_with_retry", "_forward_recording_output", "collect_recorded_parts",
                 "next_part_path", "set_output_path_arg"}
        ns = core_functions(names, TwitchLiveChatRecorder=None,
            is_chat_recording_enabled=lambda: False, get_configured_proxy=lambda: None,
            finalize_part_file=lambda path: path if path and Path(path).is_file() else None,
            log_retry_event=lambda *a, **k: None, play_notification_sound=lambda *a, **k: None,
            check_disk_space=lambda path: (10**12, False), report_av_length_mismatch=lambda *a: None)
        output_log = io.StringIO()
        with patch.object(recording_runtime, "SegmentTimingProbe", DummySourceProbe), \
             patch.object(subprocess, "Popen", side_effect=popen), \
             patch.object(tempfile, "gettempdir", return_value=str(self.directory)), \
             patch.object(sys, "stdout", output_log):
            result = ns["run_yt_dlp_with_retry"](["fake-yt-dlp", "-o", str(output), "--wait-for-video", "30"],
                str(output), max_attempts=2, base_delay=0, min_duration_seconds=0,
                post_stream_check_seconds=0, channel_name="offline_unit_test", runtime=runtime)
        part1, part2 = self.directory / "stream_part1.mp4", self.directory / "stream_part2.mp4"
        self.assertEqual(result, str(part2))
        self.assertTrue(part1.is_file())
        self.assertTrue(part2.is_file())
        self.assertNotIn("DO_NOT_LOG", output_log.getvalue())
        self.assertNotIn("__VODRECOVERY_SOURCE__", output_log.getvalue())
        data = load_session(runtime.session.journal_path)
        self.assertEqual(data["status"], "completed")
        self.assertEqual([s["reason"] for s in data["segments"]], ["initial", "network_retry"])
        self.assertEqual(data["segments"][0]["end_reason"], "network_error")
        self.assertGreaterEqual(data["segments"][0]["first_media_monotonic_time"] -
                                data["segments"][0]["started_monotonic_time"], 7200)
        self.assertEqual(runtime.session.segment_for_path(output)["segment_id"],
                         runtime.session.segment_for_path(part1)["segment_id"])
        os.utime(part1, (1234, 1234))
        resolved = recording_runtime.resolve_video_timing(data, part1, 5, legacy_mtime=1234)
        self.assertEqual(resolved["start_wall_time"], BASE_UTC)
        self.assertEqual(resolved["method"], "hls_pdt_packet_match")

    def test_reconnect_attempt_is_in_same_journal_with_its_own_anchor(self):
        output = self.directory / "stream_part2.mp4"
        runtime = self.runtime(self.directory / "stream.mp4")

        def record():
            self.clock.advance(30)
            output.write_bytes(b"resumed-media" * 200)

        process = ScriptedProcess([(record, "frame=150 time=00:00:05.00\n")], 0)
        ns = core_functions({"wait_for_reconnect_and_record", "strip_wait_for_video_flag",
                             "set_output_path_arg", "_forward_recording_output"})
        with patch.object(recording_runtime, "SegmentTimingProbe", DummySourceProbe), \
             patch.object(subprocess, "Popen", return_value=process) as popen, \
             patch.object(tempfile, "gettempdir", return_value=str(self.directory)):
            result, _ = ns["wait_for_reconnect_and_record"](["fake-yt-dlp", "-o", "old", "--wait-for-video", "30"],
                str(output), 1, 0, "offline_unit_test", reason="post_stream", runtime=runtime)
        self.assertEqual(result, str(output))
        self.assertNotIn("--wait-for-video", popen.call_args.args[0])
        data = load_session(runtime.session.journal_path)
        self.assertEqual(data["segments"][0]["reason"], "post_stream")
        self.assertEqual(data["segments"][0]["status"], "completed")
        self.assertEqual(data["segments"][0]["timing"]["source_anchor"]["video_start_utc"], BASE_UTC + 200)

    def test_source_marker_is_not_forwarded_even_if_observer_raises(self):
        process = ScriptedProcess([(lambda: None, '__VODRECOVERY_SOURCE__"https://secret.invalid/?token=SECRET"\n'),
                                   (lambda: None, "normal progress\n")], 0)
        capture = Mock()
        capture.observe_line.side_effect = [ValueError("SECRET"), False]
        ns = core_functions({"_forward_recording_output"})
        output = io.StringIO()
        with patch.object(sys, "stdout", output), self.assertLogs("test.session_integration", level="WARNING") as logs:
            ns["_forward_recording_output"](process, capture)
        self.assertEqual(output.getvalue(), "normal progress\n")
        self.assertNotIn("SECRET", "".join(logs.output))

    def test_process_session_reuses_saved_anchor_and_strict_session_filter_for_partial(self):
        final_path = self.directory / "stream.mp4"
        partial_path = Path(str(final_path) + ".part")
        partial_path.write_bytes(b"recorded-part")
        raw = self.directory / "chat.raw.jsonl"
        raw.write_text(json.dumps({"command": "PRIVMSG", "text": "original archive"}) + "\n", encoding="utf-8")
        session = RecordingSession("offline_unit_test", final_path, raw_chat_path=raw,
                                   directory=self.directory / "sessions")
        segment_id = session.begin_segment(final_path)
        session.update_segment_timing(segment_id, {"source_anchor": {
            "video_start_utc": BASE_UTC, "method": "hls_pdt_packet_match", "uncertainty_seconds": 0.25}})
        session.finish_segment(segment_id, returncode=1, reason="network_error")
        session.finish("failed")
        os.utime(partial_path, (1234, 1234))
        convert = Mock()

        def conversion(source, destination, **kwargs):
            convert(source, **kwargs)
            Path(destination).write_text('{"comments":[{"id":"test"}]}', encoding="utf-8")
            return destination

        def render(_source, destination, **_kwargs):
            Path(destination).write_bytes(b"rendered-chat")
            return True

        def composite(_video, _chat, destination, **_kwargs):
            Path(destination).write_bytes(b"complete-output")
            return True

        composite_video = Mock(side_effect=composite)
        ns = core_functions({"process_recording_session", "process_chat_for_recording"},
            TwitchLiveChatRecorder=object, get_configured_proxy=lambda: None,
            get_twitch_user_info=lambda *a, **k: (1, "offline_unit_test"),
            load_chat_position=lambda channel: {}, DEFAULT_CHAT_DELAY_SECONDS=0,
            get_ffmpeg_path=lambda: "ffmpeg", get_ffprobe_path=lambda: "ffprobe",
            recording_sessions=types.SimpleNamespace(claim_session_processing=lambda reference:
                recording_sessions.claim_session_processing(reference, directory=self.directory / "sessions")),
            convert_raw_chat_to_td_json=conversion, render_chat_video=render,
            composite_chat_onto_video=composite_video,
            get_script_directory=lambda: str(self.directory))
        with patch.object(subprocess, "check_output", return_value=b"1280,720,20"):
            self.assertTrue(ns["process_recording_session"](session.journal_path))
        kwargs = convert.call_args.kwargs
        self.assertEqual(kwargs["start_wall_time"], BASE_UTC)
        self.assertEqual(kwargs["session_id"], session.data["session_id"])
        self.assertTrue(kwargs["strict_duration"])
        self.assertIn("original archive", raw.read_text(encoding="utf-8"))
        self.assertEqual(partial_path.read_bytes(), b"recorded-part")

        # A later failed encode can leave a partial output. It must be staged
        # away from the previous playable result and reported as failed.
        destination = self.directory / "stream.mp4_with_chat.mp4"
        self.assertEqual(destination.read_bytes(), b"complete-output")
        session_id = session.data["session_id"]
        catalog = self.directory / "sessions"
        details = recording_sessions.get_session(session_id, directory=catalog)
        self.assertEqual(details["recovery"]["parts"][0]["status"], "success")

        def broken_composite(_video, _chat, staged, **_kwargs):
            self.assertNotEqual(Path(staged), destination)
            self.assertEqual(destination.read_bytes(), b"complete-output")
            Path(staged).write_bytes(b"partial-output")
            return False

        composite_video.side_effect = broken_composite
        with patch.object(subprocess, "check_output", return_value=b"1280,720,20"):
            with self.assertRaisesRegex(ValueError, "FFmpeg"):
                ns["process_recording_session"](session_id)
        self.assertEqual(destination.read_bytes(), b"complete-output")
        self.assertEqual(partial_path.read_bytes(), b"recorded-part")
        self.assertIn("original archive", raw.read_text(encoding="utf-8"))
        self.assertEqual(list(self.directory.glob(".stream-chat-*")), [])
        details = recording_sessions.get_session(session_id, directory=catalog)
        self.assertEqual(details["recovery"]["status"], "error")
        self.assertEqual(details["recovery"]["parts"][0]["status"], "failed")

        # An empty time interval completes the attempt without touching the
        # prior playable output or creating an error result.
        ns["convert_raw_chat_to_td_json"] = Mock(return_value=None)
        with patch.object(subprocess, "check_output", return_value=b"1280,720,20"):
            self.assertTrue(ns["process_recording_session"](session_id))
        details = recording_sessions.get_session(session_id, directory=catalog)
        self.assertEqual(details["state"], "video_only")
        self.assertEqual(details["recovery"]["status"], "skipped")
        self.assertEqual(details["recovery"]["parts"][0]["status"], "no_comments")
        self.assertIsNone(details["recovery"]["error"])
        self.assertEqual(destination.read_bytes(), b"complete-output")


if __name__ == "__main__":
    unittest.main()
