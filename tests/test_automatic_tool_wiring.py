from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import stream_chat_recorder as core
from lib import app_paths
from lib.launcher_recording import RecordingState


class AutomaticToolWiringTests(unittest.TestCase):
    def test_preparation_requests_only_missing_tools(self):
        line = "[LIFECYCLE] state=checking reason=tool_setup"
        with tempfile.TemporaryDirectory() as directory:
            stop_file = Path(directory) / "stop.flag"
            output = StringIO()

            def setup(missing, *, notify, should_stop):
                self.assertEqual(missing, ["ffmpeg", "ffprobe"])
                self.assertFalse(should_stop())
                stop_file.touch()
                self.assertTrue(should_stop())
                notify("Downloading FFmpeg")

            with (
                patch.object(core, "automatic_tools_enabled", return_value=True),
                patch.object(core, "find_external_tool", side_effect=lambda name: name if name == "yt-dlp" else None),
                patch("lib.tool_setup.ensure_tools", side_effect=setup) as ensure,
                redirect_stdout(output),
            ):
                core._prepare_tools(app_paths.RECORDING_TOOLS, stop_file=stop_file)
        ensure.assert_called_once()
        self.assertIn(line, output.getvalue())
        self.assertIn("Downloading FFmpeg", output.getvalue())

    def test_stopping_during_install_never_starts_capture(self):
        with tempfile.TemporaryDirectory() as directory:
            session_id = "a" * 32
            stop_file = Path(directory) / f"stop_{session_id}.flag"
            stop_file.touch()
            with (
                patch.object(core.tempfile, "gettempdir", return_value=directory),
                patch.object(core, "_prepare_tools", side_effect=InterruptedError) as prepare,
                patch.object(core, "run_yt_dlp_with_retry") as capture,
                patch.object(core, "emit_recording_lifecycle") as lifecycle,
            ):
                result = core.quick_record_stream("fixture_channel", skip_chat_gui=True,
                                                  output_dir=directory, session_id=session_id)
            self.assertIsNone(result)
            self.assertFalse(stop_file.exists())
            prepare.assert_called_once_with(app_paths.RECORDING_TOOLS, stop_file=stop_file)
            capture.assert_not_called()
            lifecycle.assert_called_once_with("cancelled", "stopped")

    def test_gui_worker_cannot_download_tools(self):
        output = StringIO()
        stop_file = Path(tempfile.gettempdir()) / "unused-fixture-stop.flag"
        with (
            patch.object(core, "automatic_tools_enabled", return_value=True),
            patch.object(core, "find_external_tool", return_value=None),
            patch.dict(os.environ, {app_paths.TOOL_DOWNLOADS_ENV: "0"}),
            patch("lib.tool_setup.ensure_tools") as installer,
            redirect_stdout(output),
        ):
            with self.assertRaises(FileNotFoundError):
                core._prepare_tools(app_paths.RECORDING_TOOLS, stop_file=stop_file)
        installer.assert_not_called()
        self.assertIn("[TOOL_SETUP_ERROR]", output.getvalue())

    def test_failed_download_remains_visible_after_child_exits(self):
        output = StringIO()
        stop_file = Path(tempfile.gettempdir()) / "unused-fixture-stop.flag"
        error = OSError("Tool download unavailable")
        with (
            patch.object(core, "automatic_tools_enabled", return_value=True),
            patch.object(core, "find_external_tool", return_value=None),
            patch("lib.tool_setup.ensure_tools", side_effect=error),
            redirect_stdout(output),
        ):
            with self.assertRaises(OSError):
                core._prepare_tools(app_paths.RECORDING_TOOLS, stop_file=stop_file)

        state = RecordingState("fixture", Path(tempfile.gettempdir()), "waiting")
        for line in output.getvalue().splitlines():
            state.consume(line)
        state.finish(returncode=1)
        self.assertEqual(state.reason, "tool_setup")
        self.assertEqual(state.detail, str(error))
        self.assertFalse(state.active)
