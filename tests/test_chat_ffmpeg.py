"""Short synthetic-media integration check, without any live recording files."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from lib import chat_recorder as chat


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools not installed")
class CompositeIntegrationTests(unittest.TestCase):
    def test_masked_overlay_retains_video_audio_and_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, overlay, mask, output = [Path(tmp) / name for name in ("source.mp4", "chat.mp4", "mask.mp4", "result.mp4")]
            subprocess.run([
                "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=blue:s=320x180:r=5:d=1",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(source)
            ], check=True, capture_output=True, timeout=20)
            for path, color in ((overlay, "red"), (mask, "white")):
                subprocess.run([
                    "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s=80x80:r=5:d=1",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)
                ], check=True, capture_output=True, timeout=20)
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            with patch.object(chat, "is_nvenc_available", return_value=False):
                success = chat.composite_chat_onto_video(
                    str(source), str(overlay), str(output), mask_path=str(mask),
                    overlay_x=220, overlay_y=20, opacity=75, chat_width=80, chat_height=80,
                    target_width=320, target_height=180, total_duration=1)
            self.assertTrue(success)
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), digest)
            result = subprocess.run([
                "ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration", "-of", "json", str(output)
            ], check=True, capture_output=True, text=True, timeout=10)
            info = json.loads(result.stdout)
            self.assertEqual({s["codec_type"] for s in info["streams"]}, {"video", "audio"})
            video = next(s for s in info["streams"] if s["codec_type"] == "video")
            self.assertEqual((video["width"], video["height"]), (320, 180))
            self.assertAlmostEqual(float(info["format"]["duration"]), 1, delta=0.2)


if __name__ == "__main__":
    unittest.main()
