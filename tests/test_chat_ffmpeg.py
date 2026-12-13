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
        "stream=codec_type,codec_name,pix_fmt,width,height,channels,duration:format=duration",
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
        self.assertIn("[1:v][2:v]alphamerge,tpad=stop_mode=clone:stop=-1[chat];", backed)
        self.assertIn("[dimmed][chat]overlay=0:0:shortest=1:format=yuv420[chat_box];", backed)
        self.assertIn("[base_orig][chat_box]overlay=1500:20:shortest=1:format=yuv420[out]", backed)

        plain = chat.build_composite_filter(
            "overlay", target_width=1280, target_height=720,
            overlay_x=880, overlay_y=20, opacity=0, chat_width=380, chat_height=680, has_mask=False,
        )
        self.assertIn("[1:v]tpad=stop_mode=clone:stop=-1[chat];", plain)
        self.assertIn("[v_norm][chat]overlay=880:20:shortest=1:format=yuv420[out]", plain)

        side = chat.build_composite_filter("side", target_width=1280, target_height=720)
        self.assertEqual(
            side,
            "[0:v]scale=1280:720,format=yuv420p[v_norm];"
            "[1:v]tpad=stop_mode=clone:stop=-1[chat];"
            "[v_norm][chat]hstack=inputs=2:shortest=1,format=yuv420p[out]",
        )

        side_with_width = chat.build_composite_filter("side", target_width=1280, target_height=720, chat_width=380)
        self.assertEqual(
            side_with_width,
            "[0:v]scale=1280:720,format=yuv420p,pad=w=1660:h=720:x=0:y=0:color=black[v_pad];"
            "[1:v]scale=380:720,tpad=stop_mode=clone:stop=-1[chat];"
            "[v_pad][chat]overlay=1280:0:shortest=1:format=yuv420[out]",
        )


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

    def test_mixed_fps_discontinuity_preserves_60fps_stereo_and_no_frozen_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            s1, s2, s3 = root / "s1.ts", root / "s2.ts", root / "s3.ts"
            mixed = root / "mixed.ts"
            overlay, mask, output = root / "chat.mp4", root / "mask.mp4", root / "result.mp4"

            subprocess.run([
                "ffmpeg", "-v", "error", "-y",
                "-f", "lavfi", "-i", "color=c=blue:s=160x90:r=30:d=2",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-ac", "2", "-f", "mpegts", str(s1),
            ], check=True, capture_output=True, timeout=30)
            subprocess.run([
                "ffmpeg", "-v", "error", "-y",
                "-f", "lavfi", "-i", "color=c=green:s=160x90:r=60:d=2",
                "-f", "lavfi", "-i", "sine=frequency=660:duration=2",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-ac", "1", "-output_ts_offset", "25", "-f", "mpegts", str(s2),
            ], check=True, capture_output=True, timeout=30)
            subprocess.run([
                "ffmpeg", "-v", "error", "-y",
                "-f", "lavfi", "-i", "color=c=blue:s=160x90:r=30:d=1",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-ac", "2", "-output_ts_offset", "27", "-f", "mpegts", str(s3),
            ], check=True, capture_output=True, timeout=30)
            mixed.write_bytes(s1.read_bytes() + s2.read_bytes() + s3.read_bytes())

            for path, color in ((overlay, "red"), (mask, "black")):
                subprocess.run([
                    "ffmpeg", "-v", "error", "-y",
                    "-f", "lavfi", "-i", f"color=c={color}:s=64x64:r=30:d=32",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path),
                ], check=True, capture_output=True, timeout=30)

            with (
                patch.object(chat, "is_nvenc_available", return_value=False),
                patch.object(chat, "is_amf_available", return_value=False),
                patch.object(chat, "is_qsv_available", return_value=False),
            ):
                success = chat.composite_chat_onto_video(
                    str(mixed), str(overlay), str(output), mask_path=str(mask),
                    overlay_x=0, overlay_y=0, opacity=50, chat_width=64, chat_height=64,
                    target_width=160, target_height=90, total_duration=30,
                )

            self.assertTrue(success)
            info = _probe_streams(output)
            video = next(s for s in info["streams"] if s["codec_type"] == "video")
            audio = next(s for s in info["streams"] if s["codec_type"] == "audio")
            self.assertGreaterEqual(float(video["duration"]), 4.6)
            self.assertLessEqual(float(video["duration"]), 5.5)
            self.assertEqual(audio["channels"], 2)
            self.assertGreaterEqual(float(audio["duration"]), 4.6)
            self.assertLessEqual(float(audio["duration"]), 5.5)

            pkt_res = subprocess.run([
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(output),
            ], check=True, capture_output=True, text=True, timeout=15)
            pts = sorted(
                float(line.strip().split(",")[0])
                for line in pkt_res.stdout.splitlines()
                if line.strip() and line.strip().split(",")[0] != "N/A"
            )
            self.assertGreaterEqual(len(pts), 195)
            rel = [t - pts[0] for t in pts]
            frames_60 = sum(1 for t in rel if 2.2 <= t < 3.7)
            self.assertGreaterEqual(frames_60, 75)

    def test_shorter_chat_does_not_truncate_video_and_preserves_mask_alpha(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base, overlay, mask, output = (
                root / "base.mp4", root / "chat_short.mp4", root / "mask_short.mp4", root / "out.mp4"
            )
            subprocess.run([
                "ffmpeg", "-v", "error", "-y",
                "-f", "lavfi", "-i", "color=c=blue:s=128x128:r=30:d=3",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "2", str(base),
            ], check=True, capture_output=True, timeout=20)
            for path, color in ((overlay, "red"), (mask, "black")):
                subprocess.run([
                    "ffmpeg", "-v", "error", "-y",
                    "-f", "lavfi", "-i", f"color=c={color}:s=64x64:r=30:d=1",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path),
                ], check=True, capture_output=True, timeout=20)

            with (
                patch.object(chat, "is_nvenc_available", return_value=False),
                patch.object(chat, "is_amf_available", return_value=False),
                patch.object(chat, "is_qsv_available", return_value=False),
            ):
                success = chat.composite_chat_onto_video(
                    str(base), str(overlay), str(output), mask_path=str(mask),
                    overlay_x=0, overlay_y=0, opacity=0, chat_width=64, chat_height=64,
                    target_width=128, target_height=128, total_duration=3,
                )

            self.assertTrue(success)
            info = _probe_streams(output)
            video = next(s for s in info["streams"] if s["codec_type"] == "video")
            self.assertGreaterEqual(float(video["duration"]), 2.8)

            sample = subprocess.run([
                "ffmpeg", "-v", "error", "-ss", "2.5", "-i", str(output), "-frames:v", "1",
                "-vf", "format=rgb24,crop=1:1:10:10", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
            ], check=True, capture_output=True, timeout=15)
            r, g, b = sample.stdout[:3]
            self.assertLess(r, 40)
            self.assertLess(g, 40)
            self.assertGreater(b, 200)

    def test_side_layout_with_longer_and_shorter_chat_matches_video_duration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / "base.mp4"
            subprocess.run([
                "ffmpeg", "-v", "error", "-y",
                "-f", "lavfi", "-i", "color=c=blue:s=128x128:r=30:d=3",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "2", str(base),
            ], check=True, capture_output=True, timeout=20)

            for tag, dur in (("short", 1), ("long", 5)):
                chat_file = root / f"chat_{tag}.mp4"
                out_file = root / f"out_{tag}.mp4"
                subprocess.run([
                    "ffmpeg", "-v", "error", "-y",
                    "-f", "lavfi", "-i", f"color=c=red:s=64x128:r=30:d={dur}",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(chat_file),
                ], check=True, capture_output=True, timeout=20)

                with (
                    patch.object(chat, "is_nvenc_available", return_value=False),
                    patch.object(chat, "is_amf_available", return_value=False),
                    patch.object(chat, "is_qsv_available", return_value=False),
                ):
                    success = chat.composite_chat_onto_video(
                        str(base), str(chat_file), str(out_file), layout="side",
                        chat_width=64, chat_height=128, target_width=128, target_height=128,
                        total_duration=3,
                    )

                self.assertTrue(success)
                info = _probe_streams(out_file)
                video = next(s for s in info["streams"] if s["codec_type"] == "video")
                self.assertEqual((video["width"], video["height"]), (192, 128))
                self.assertGreaterEqual(float(video["duration"]), 2.8)
                self.assertLessEqual(float(video["duration"]), 3.3)


if __name__ == "__main__":
    unittest.main()
