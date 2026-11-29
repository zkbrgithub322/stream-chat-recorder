"""Short synthetic-media integration check and filtergraph/encoder unit tests."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from lib import chat_recorder as chat


def _make_synthetic_media(tmp_dir: Path):
    source, overlay, mask, output = [
        tmp_dir / name for name in ("source.mp4", "chat.mp4", "mask.mp4", "result.mp4")
    ]
    subprocess.run([
        "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=blue:s=320x180:r=5:d=1",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(source)
    ], check=True, capture_output=True, timeout=20)
    for path, color in ((overlay, "red"), (mask, "white")):
        subprocess.run([
            "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s=80x80:r=5:d=1",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)
        ], check=True, capture_output=True, timeout=20)
    return source, overlay, mask, output


def _probe_streams(media_path: Path) -> dict:
    result = subprocess.run([
        "ffprobe", "-v", "error", "-show_entries",
        "stream=codec_type,codec_name,pix_fmt,width,height:format=duration",
        "-of", "json", str(media_path),
    ], check=True, capture_output=True, text=True, timeout=10)
    return json.loads(result.stdout)


class EncoderAndFilterTests(unittest.TestCase):
    def test_select_video_encoder_prefers_nvenc_then_amf_then_qsv_then_cpu(self):
        with (
            patch.object(chat, "is_nvenc_available", return_value=True),
            patch.object(chat, "is_amf_available", return_value=True),
            patch.object(chat, "is_qsv_available", return_value=True),
        ):
            args, label, is_hw = chat.select_video_encoder()
            self.assertIn("h264_nvenc", args)
            self.assertIn("NVIDIA NVENC", label)
            self.assertTrue(is_hw)

        with (
            patch.object(chat, "is_nvenc_available", return_value=False),
            patch.object(chat, "is_amf_available", return_value=True),
            patch.object(chat, "is_qsv_available", return_value=True),
        ):
            args, label, is_hw = chat.select_video_encoder()
            self.assertIn("h264_amf", args)
            self.assertIn("AMD AMF", label)
            self.assertTrue(is_hw)

        with (
            patch.object(chat, "is_nvenc_available", return_value=False),
            patch.object(chat, "is_amf_available", return_value=False),
            patch.object(chat, "is_qsv_available", return_value=True),
        ):
            args, label, is_hw = chat.select_video_encoder()
            self.assertIn("h264_qsv", args)
            self.assertIn("Intel Quick Sync", label)
            self.assertTrue(is_hw)

        with (
            patch.object(chat, "is_nvenc_available", return_value=False),
            patch.object(chat, "is_amf_available", return_value=False),
            patch.object(chat, "is_qsv_available", return_value=False),
        ):
            args, label, is_hw = chat.select_video_encoder()
            self.assertIn("libx264", args)
            self.assertEqual(label, "x264 (CPU)")
            self.assertFalse(is_hw)

    def test_build_composite_filter_keeps_main_stream_yuv420p(self):
        backed = chat.build_composite_filter(
            "overlay", target_width=1920, target_height=1080,
            overlay_x=1500, overlay_y=20, opacity=75, chat_width=380, chat_height=720, has_mask=True,
        )
        self.assertIn("[0:v]scale=1920:1080,format=yuv420p[v_norm];", backed)
        self.assertIn("[dimmed][chat]overlay=0:0:eof_action=repeat:format=yuv420[chat_box];", backed)
        self.assertIn("[base_orig][chat_box]overlay=1500:20:eof_action=repeat:format=yuv420[out]", backed)

        plain = chat.build_composite_filter(
            "overlay", target_width=1280, target_height=720,
            overlay_x=880, overlay_y=20, opacity=0, chat_width=380, chat_height=680, has_mask=False,
        )
        self.assertIn("[v_norm][1:v]overlay=880:20:eof_action=repeat:format=yuv420[out]", plain)

        side = chat.build_composite_filter("side", target_width=1280, target_height=720)
        self.assertEqual(side, "[0:v]scale=1280:720,format=yuv420p[v_norm];[v_norm][1:v]hstack=inputs=2,format=yuv420p[out]")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools not installed")
class CompositeIntegrationTests(unittest.TestCase):
    def test_masked_overlay_retains_video_audio_and_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, overlay, mask, output = _make_synthetic_media(Path(tmp))
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            with (
                patch.object(chat, "is_nvenc_available", return_value=False),
                patch.object(chat, "is_amf_available", return_value=False),
                patch.object(chat, "is_qsv_available", return_value=False),
            ):
                success = chat.composite_chat_onto_video(
                    str(source), str(overlay), str(output), mask_path=str(mask),
                    overlay_x=220, overlay_y=20, opacity=75, chat_width=80, chat_height=80,
                    target_width=320, target_height=180, total_duration=1,
                )
            self.assertTrue(success)
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), digest)
            info = _probe_streams(output)
            self.assertEqual({s["codec_type"] for s in info["streams"]}, {"video", "audio"})
            video = next(s for s in info["streams"] if s["codec_type"] == "video")
            self.assertEqual((video["width"], video["height"]), (320, 180))
            self.assertEqual(video["pix_fmt"], "yuv420p")
            self.assertAlmostEqual(float(info["format"]["duration"]), 1, delta=0.2)

    def test_composite_falls_back_to_cpu_when_hardware_encoder_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, overlay, mask, output = _make_synthetic_media(Path(tmp))
            output.write_bytes(b"stale-or-partial")
            with patch.object(
                chat, "select_video_encoder",
                return_value=(["-c:v", "h264_missing_hw_encoder"], "Broken GPU", True),
            ):
                success = chat.composite_chat_onto_video(
                    str(source), str(overlay), str(output), mask_path=str(mask),
                    overlay_x=220, overlay_y=20, opacity=75, chat_width=80, chat_height=80,
                    target_width=320, target_height=180, total_duration=1,
                )
            self.assertTrue(success)
            info = _probe_streams(output)
            video = next(s for s in info["streams"] if s["codec_type"] == "video")
            self.assertEqual(video["codec_name"], "h264")
            self.assertEqual(video["pix_fmt"], "yuv420p")

    def test_real_auto_detected_encoder_produces_valid_composite(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, overlay, mask, output = _make_synthetic_media(Path(tmp))
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            success = chat.composite_chat_onto_video(
                str(source), str(overlay), str(output), mask_path=str(mask),
                overlay_x=220, overlay_y=20, opacity=75, chat_width=80, chat_height=80,
                target_width=320, target_height=180, total_duration=1,
            )
            self.assertTrue(success)
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), digest)
            info = _probe_streams(output)
            self.assertEqual({s["codec_type"] for s in info["streams"]}, {"video", "audio"})
            video = next(s for s in info["streams"] if s["codec_type"] == "video")
            self.assertEqual(video["codec_name"], "h264")
            self.assertEqual(video["pix_fmt"], "yuv420p")
            self.assertEqual((video["width"], video["height"]), (320, 180))


if __name__ == "__main__":
    unittest.main()
