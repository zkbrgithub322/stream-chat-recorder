import io
import os
import sys
import unittest
from unittest.mock import patch

from stream_chat_recorder_gui import _restore_cli_output_streams


class CLIOutputTests(unittest.TestCase):
    def test_existing_legacy_encoded_pipes_are_reconfigured(self):
        payload = "\u26a0 \u0427\u0430\u0442"
        stdout_content = io.BytesIO()
        stderr_content = io.BytesIO()
        with (
            io.TextIOWrapper(stdout_content, encoding="cp1251") as stdout,
            io.TextIOWrapper(stderr_content, encoding="cp1251") as stderr,
            patch.object(sys, "stdout", stdout),
            patch.object(sys, "stderr", stderr),
        ):
            _restore_cli_output_streams()
            print(payload)
            print(payload, file=sys.stderr)
            self.assertEqual(stdout_content.getvalue(), (payload + os.linesep).encode("utf-8"))
            self.assertEqual(stderr_content.getvalue(), (payload + os.linesep).encode("utf-8"))
