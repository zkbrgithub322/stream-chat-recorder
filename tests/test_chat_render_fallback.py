import base64
import contextlib
import io
import json
import logging
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

from lib import chat_assets, chat_recorder


_VALID_PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16
_VALID_PNG_CHAN = b"\x89PNG\r\n\x1a\n" + b"1" * 16
_VALID_GIF = b"GIF89a" + b"2" * 16
_VALID_WEBP = b"RIFF" + b"\x10\x00\x00\x00" + b"WEBP" + b"3" * 16


class _FakeStdout:
    def __init__(self, payload: bytes):
        self._stream = io.BytesIO(payload)
        self.closed = False

    def read(self, size=-1):
        return self._stream.read(size)

    def close(self):
        self.closed = True
        self._stream.close()


class _FakeRenderProcess:
    def __init__(self, returncode, stdout_text, write_output_to=None, write_bytes=b"MP4DATA"):
        self.returncode = returncode
        self.stdout = _FakeStdout(stdout_text.encode("utf-8"))
        self._write_output_to = write_output_to
        self._write_bytes = write_bytes

    def wait(self):
        if self._write_output_to and self.returncode == 0:
            Path(self._write_output_to).write_bytes(self._write_bytes)
        return self.returncode


class _FakeHttpResponse:
    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class ChatRenderFallbackTests(unittest.TestCase):
    def setUp(self):
        chat_recorder._TD_ONLINE_FETCH_BLOCKED = False

    def tearDown(self):
        chat_recorder._TD_ONLINE_FETCH_BLOCKED = False

    def test_captures_cli_error_logs_when_render_fails_mid_render(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            chat_json = root / "chat.json"
            chat_json.write_text('{"comments": []}', encoding="utf-8")
            out_mp4 = root / "out_chat.mp4"
            logs = []

            def fake_popen(cmd, **kwargs):
                return _FakeRenderProcess(
                    1,
                    "TwitchDownloaderCLI 1.56.5\n"
                    "[STATUS] - Rendering Video 40%\n"
                    "<ERROR> ffmpeg muxer error: No space left on device\n",
                )

            with (
                patch.object(chat_recorder, "get_twitch_downloader_cli_path", return_value="TwitchDownloaderCLI.exe"),
                patch.object(chat_recorder, "find_external_tool", return_value="ffmpeg.exe"),
                patch.object(chat_recorder.subprocess, "Popen", side_effect=fake_popen) as popen_mock,
                patch.object(chat_recorder, "prepare_embedded_chat_json") as embed_mock,
                self.assertLogs(chat_recorder.logger, level="ERROR") as captured_logs,
            ):
                ok = chat_recorder.render_chat_video(
                    str(chat_json),
                    str(out_mp4),
                    log_callback=logs.append,
                )

            self.assertFalse(ok)
            self.assertEqual(popen_mock.call_count, 1)
            embed_mock.assert_not_called()
            self.assertFalse(chat_recorder._TD_ONLINE_FETCH_BLOCKED)
            self.assertTrue(any("No space left on device" in line for line in logs))
            self.assertTrue(any("No space left on device" in line for line in captured_logs.output))

    def test_does_not_fallback_on_missing_input_json_error(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            out_mp4 = root / "out_chat.mp4"
            logs = []

            def fake_popen(cmd, **kwargs):
                return _FakeRenderProcess(
                    1,
                    "TwitchDownloaderCLI 1.56.5\n"
                    "Unhandled exception. System.AggregateException: One or more errors occurred. (Json file does not exist)\n"
                    " ---> System.IO.IOException: Json file does not exist\n",
                )

            with (
                patch.object(chat_recorder, "get_twitch_downloader_cli_path", return_value="TwitchDownloaderCLI.exe"),
                patch.object(chat_recorder, "find_external_tool", return_value="ffmpeg.exe"),
                patch.object(chat_recorder.subprocess, "Popen", side_effect=fake_popen) as popen_mock,
                patch.object(chat_recorder, "prepare_embedded_chat_json") as embed_mock,
            ):
                ok = chat_recorder.render_chat_video(
                    str(root / "missing.json"),
                    str(out_mp4),
                    log_callback=logs.append,
                )

            self.assertFalse(ok)
            self.assertEqual(popen_mock.call_count, 1)
            embed_mock.assert_not_called()
            self.assertFalse(chat_recorder._TD_ONLINE_FETCH_BLOCKED)
            self.assertTrue(any("Json file does not exist" in line for line in logs))

    def test_detects_badge_null_crash_embeds_assets_and_uses_offline_subsequently(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            chat_json = root / "chat.json"
            chat_json.write_text('{"comments": [], "embeddedData": {}}', encoding="utf-8")
            out_mp4 = root / "out_chat.mp4"
            mask_mp4 = root / "out_chat_mask.mp4"
            out_mp4.write_bytes(b"stale")
            mask_mp4.write_bytes(b"stale-mask")

            recorded_cmds = []
            seen_temp_files = []
            logs = []

            badge_crash_output = (
                "TwitchDownloaderCLI 1.56.5 Copyright (c) lay295 and contributors\n"
                "[STATUS] - Fetching Images [1/2]\n"
                "Unhandled exception. System.AggregateException: One or more errors occurred. "
                "(Value cannot be null. (Parameter 'source'))\n"
                " ---> System.ArgumentNullException: Value cannot be null. (Parameter 'source')\n"
                "   at TwitchDownloaderCore.TwitchHelper.GetChatBadgesData(List`1 comments, Int32 streamerId)\n"
            )

            def fake_prepare(src, dst, *, proxy=None, log_callback=None):
                data = json.loads(Path(src).read_text(encoding="utf-8"))
                data["embeddedData"] = {"twitchBadges": [{"name": "vip", "versions": {}}]}
                Path(dst).write_text(json.dumps(data), encoding="utf-8")
                seen_temp_files.append(Path(dst))
                return {"badges": 1, "first_party": 0, "third_party": 0, "bits": 0}

            def fake_popen(cmd, **kwargs):
                recorded_cmds.append(list(cmd))
                out_arg = cmd[cmd.index("-o") + 1]
                if "--offline" in cmd:
                    in_arg = cmd[cmd.index("-i") + 1]
                    embedded = json.loads(Path(in_arg).read_text(encoding="utf-8"))
                    self.assertTrue(embedded["embeddedData"]["twitchBadges"])
                    return _FakeRenderProcess(0, "[STATUS] - Rendering Video 100%\n", write_output_to=out_arg)
                return _FakeRenderProcess(-532462766, badge_crash_output)

            with (
                patch.object(chat_recorder, "get_twitch_downloader_cli_path", return_value="TwitchDownloaderCLI.exe"),
                patch.object(chat_recorder, "find_external_tool", return_value="ffmpeg.exe"),
                patch.object(chat_recorder.subprocess, "Popen", side_effect=fake_popen),
                patch.object(chat_recorder, "prepare_embedded_chat_json", side_effect=fake_prepare) as embed_mock,
            ):
                ok_first = chat_recorder.render_chat_video(
                    str(chat_json),
                    str(out_mp4),
                    generate_mask=True,
                    proxy="http://127.0.0.1:2080",
                    log_callback=logs.append,
                )
                self.assertTrue(ok_first)
                self.assertTrue(chat_recorder._TD_ONLINE_FETCH_BLOCKED)
                self.assertEqual(len(recorded_cmds), 2)
                self.assertNotIn("--offline", recorded_cmds[0])
                self.assertIn("--offline", recorded_cmds[1])
                self.assertEqual(recorded_cmds[1].count("--ffmpeg-path"), 1)
                self.assertFalse(mask_mp4.exists())
                self.assertTrue(all(not tmp_file.exists() for tmp_file in seen_temp_files))
                self.assertTrue(any("GetChatBadgesData" in line for line in logs))
                self.assertEqual(embed_mock.call_args.kwargs["proxy"], "http://127.0.0.1:2080")

                ok_second = chat_recorder.render_chat_video(str(chat_json), str(out_mp4))
                self.assertTrue(ok_second)
                self.assertEqual(len(recorded_cmds), 3)
                self.assertIn("--offline", recorded_cmds[2])

    def test_detects_bits_null_reference_crash_and_falls_back(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            chat_json = root / "chat.json"
            chat_json.write_text('{"comments": []}', encoding="utf-8")
            out_mp4 = root / "out_chat.mp4"

            bits_crash_output = (
                "[STATUS] - Fetching Images [1/2]\n"
                "Unhandled exception. System.AggregateException: One or more errors occurred.\n"
                " ---> System.NullReferenceException: Object reference not set to an instance of an object.\n"
                "   at TwitchDownloaderCore.TwitchHelper.GetBits(List`1 comments, String cacheFolder)\n"
            )

            def fake_prepare(src, dst, **_kwargs):
                Path(dst).write_text('{"comments": [], "embeddedData": {}}', encoding="utf-8")
                return {"badges": 0, "first_party": 0, "third_party": 0, "bits": 0}

            def fake_popen(cmd, **kwargs):
                out_arg = cmd[cmd.index("-o") + 1]
                if "--offline" in cmd:
                    return _FakeRenderProcess(0, "[STATUS] - Rendering Video 100%\n", write_output_to=out_arg)
                return _FakeRenderProcess(-532462766, bits_crash_output)

            with (
                patch.object(chat_recorder, "get_twitch_downloader_cli_path", return_value="TwitchDownloaderCLI.exe"),
                patch.object(chat_recorder, "find_external_tool", return_value="ffmpeg.exe"),
                patch.object(chat_recorder.subprocess, "Popen", side_effect=fake_popen),
                patch.object(chat_recorder, "prepare_embedded_chat_json", side_effect=fake_prepare),
            ):
                self.assertTrue(chat_recorder.render_chat_video(str(chat_json), str(out_mp4)))
                self.assertTrue(chat_recorder._TD_ONLINE_FETCH_BLOCKED)

    def test_online_asset_fallback_avoids_duplicate_lines_and_error_logs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            chat_json = root / "chat.json"
            chat_json.write_text('{"comments": [], "embeddedData": {}}', encoding="utf-8")
            out_mp4 = root / "out_chat.mp4"
            logs = []

            badge_crash_output = (
                "TwitchDownloaderCLI 1.56.5\n"
                "[STATUS] - Fetching Images [1/2]\n"
                "Unhandled exception. System.AggregateException: One or more errors occurred. "
                "(Value cannot be null. (Parameter 'source'))\n"
                " ---> System.ArgumentNullException: Value cannot be null. (Parameter 'source')\n"
                "   at TwitchDownloaderCore.TwitchHelper.GetChatBadgesData(List`1 comments, Int32 streamerId)\n"
            )

            def fake_prepare(src, dst, **_kwargs):
                Path(dst).write_text('{"comments": [], "embeddedData": {}}', encoding="utf-8")
                return {"badges": 1, "first_party": 0, "third_party": 0, "bits": 0}

            def fake_popen(cmd, **kwargs):
                out_arg = cmd[cmd.index("-o") + 1]
                if "--offline" in cmd:
                    return _FakeRenderProcess(0, "[STATUS] - Rendering Video 100%\n", write_output_to=out_arg)
                return _FakeRenderProcess(-532462766, badge_crash_output)

            stdout_buf = io.StringIO()
            with (
                patch.object(chat_recorder, "get_twitch_downloader_cli_path", return_value="TwitchDownloaderCLI.exe"),
                patch.object(chat_recorder, "find_external_tool", return_value="ffmpeg.exe"),
                patch.object(chat_recorder.subprocess, "Popen", side_effect=fake_popen),
                patch.object(chat_recorder, "prepare_embedded_chat_json", side_effect=fake_prepare),
                contextlib.redirect_stdout(stdout_buf),
                self.assertLogs(chat_recorder.logger, level="INFO") as captured_logs,
            ):
                ok = chat_recorder.render_chat_video(
                    str(chat_json),
                    str(out_mp4),
                    log_callback=logs.append,
                )

            self.assertTrue(ok)
            self.assertTrue(all(rec.levelno < logging.WARNING for rec in captured_logs.records))
            self.assertEqual(sum("embedding badges/emotes via Python" in line for line in logs), 1)
            self.assertEqual(sum("GetChatBadgesData" in line for line in logs), 1)
            out_text = stdout_buf.getvalue()
            self.assertNotIn("Chat render failed", out_text)
            self.assertNotIn("embedding badges/emotes via Python", out_text)


class ChatAssetsEmbeddingTests(unittest.TestCase):
    def _sample_chat_root(self):
        return {
            "FileInfo": {"Version": {"Major": 1, "Minor": 4, "Patch": 0}},
            "streamer": {"name": "streamer", "login": "streamer", "id": 12345},
            "video": {"title": "Live", "id": "1", "start": 0, "end": 60, "length": 60},
            "comments": [
                {
                    "_id": "m1",
                    "commenter": {"display_name": "u1", "_id": "1", "name": "u1"},
                    "message": {
                        "body": "PogChamp KEKL FfzEmote StvZWCheer100",
                        "bits_spent": 0,
                        "fragments": [
                            {"text": "PogChamp", "emoticon": {"emoticon_id": "305954156"}},
                            {"text": " ", "emoticon": None},
                            {"text": "Custom1p", "emoticon": {"emoticon_id": "emotesv2_missing2x"}},
                        ],
                        "user_badges": [
                            {"_id": "vip", "version": "1"},
                            {"_id": "subscriber", "version": "0"},
                            {"_id": "corrupt_badge", "version": "1"},
                        ],
                        "emoticons": [{"_id": "305954156", "begin": 0, "end": 7}],
                    },
                },
                {
                    "_id": "m2",
                    "commenter": {"display_name": "u2", "_id": "2", "name": "u2"},
                    "message": {
                        "body": "KEKL StvZW privateEmote hiddenEmote Cheer100",
                        "bits_spent": 100,
                        "fragments": [{"text": "KEKL StvZW privateEmote hiddenEmote Cheer100", "emoticon": None}],
                        "user_badges": [{"_id": "vip", "version": "1"}],
                        "emoticons": [],
                    },
                },
            ],
            "embeddedData": {"thirdParty": [], "firstParty": [], "twitchBadges": [], "twitchBits": []},
        }

    def test_embeds_badges_emotes_bits_and_uses_disk_cache(self):
        calls = []

        def fake_open_request(req, timeout=15, proxy=None):
            url = req.full_url
            calls.append((url, proxy))
            if url == chat_assets.TWITCH_GQL_URL:
                q = json.loads(req.data.decode("utf-8"))["query"]
                if "broadcastBadges" in q:
                    payload = {
                        "data": {
                            "user": {
                                "broadcastBadges": [
                                    {
                                        "setID": "subscriber",
                                        "version": "0",
                                        "title": "Channel Sub",
                                        "description": "Custom",
                                        "imageURL": "https://cdn.example/badges/chan_sub.png",
                                    }
                                ]
                            }
                        }
                    }
                elif "cheerConfig" in q:
                    payload = {
                        "data": {
                            "cheerConfig": {
                                "groups": [
                                    {
                                        "templateURL": "https://cdn.example/bits/PREFIX/BACKGROUND/ANIMATION/TIER/SCALE.EXTENSION",
                                        "nodes": [
                                            {"id": "Cheer", "prefix": "Cheer", "tiers": [{"bits": 100}]}
                                        ],
                                    }
                                ]
                            },
                            "user": {"cheer": {"cheerGroups": []}},
                        }
                    }
                else:
                    payload = {
                        "data": {
                            "badges": [
                                {
                                    "setID": "vip",
                                    "version": "1",
                                    "title": "VIP",
                                    "description": "VIP",
                                    "imageURL": "https://cdn.example/badges/vip.png",
                                },
                                {
                                    "setID": "subscriber",
                                    "version": "0",
                                    "title": "Global Sub",
                                    "description": "Global",
                                    "imageURL": "https://cdn.example/badges/global_sub.png",
                                },
                                {
                                    "setID": "corrupt_badge",
                                    "version": "1",
                                    "title": "Bad",
                                    "description": "Bad",
                                    "imageURL": "https://cdn.example/badges/corrupt.png",
                                },
                                {
                                    "setID": "unused_badge",
                                    "version": "1",
                                    "title": "Unused",
                                    "description": "Unused",
                                    "imageURL": "https://cdn.example/badges/unused.png",
                                },
                            ]
                        }
                    }
                return _FakeHttpResponse(json.dumps(payload).encode("utf-8"))

            if url == "https://cdn.example/badges/chan_sub.png":
                return _FakeHttpResponse(_VALID_PNG_CHAN)
            if url == "https://cdn.example/badges/corrupt.png":
                return _FakeHttpResponse(b"<html>not an image</html>")
            if url == "https://cdn.example/badges/vip.png":
                return _FakeHttpResponse(_VALID_PNG)
            if url == "https://static-cdn.jtvnw.net/emoticons/v2/305954156/default/dark/2.0":
                return _FakeHttpResponse(_VALID_PNG)
            if url == "https://static-cdn.jtvnw.net/emoticons/v2/emotesv2_missing2x/default/dark/2.0":
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            if url == "https://static-cdn.jtvnw.net/emoticons/v2/emotesv2_missing2x/default/dark/1.0":
                return _FakeHttpResponse(_VALID_GIF)
            if url == "https://api.betterttv.net/3/cached/emotes/global":
                return _FakeHttpResponse(json.dumps([{"id": "b1", "code": "KEKL"}, {"id": "b_unused", "code": "NotUsed"}]).encode("utf-8"))
            if url == "https://api.betterttv.net/3/cached/users/twitch/12345":
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            if url == "https://cdn.betterttv.net/emote/b1/2x":
                return _FakeHttpResponse(_VALID_GIF)
            if url == "https://api.betterttv.net/3/cached/frankerfacez/emotes/global":
                return _FakeHttpResponse(b"[]")
            if url == "https://api.betterttv.net/3/cached/frankerfacez/users/twitch/12345":
                return _FakeHttpResponse(b"[]")
            if url == "https://7tv.io/v3/emote-sets/global":
                return _FakeHttpResponse(json.dumps({
                    "emotes": [
                        {
                            "id": "stv_dup",
                            "name": "KEKL",
                            "flags": 0,
                            "data": {"flags": 0, "host": {"url": "//cdn.7tv.app/emote/stv_dup", "files": [{"name": "2x.webp", "format": "WEBP"}]}},
                        },
                        {
                            "id": "stv_zw",
                            "name": "StvZW",
                            "flags": 0,
                            "data": {"flags": 256, "host": {"url": "//cdn.7tv.app/emote/stv_zw", "files": [{"name": "2x.webp", "format": "WEBP"}]}},
                        },
                        {
                            "id": "stv_priv",
                            "name": "privateEmote",
                            "flags": 0,
                            "data": {"flags": chat_assets._STV_FLAG_PRIVATE, "host": {"url": "//cdn.7tv.app/emote/p", "files": [{"name": "2x.webp", "format": "WEBP"}]}},
                        },
                        {
                            "id": "stv_bad",
                            "name": "hiddenEmote",
                            "flags": 0,
                            "data": {"flags": chat_assets._STV_FLAG_TWITCH_DISALLOWED, "host": {"url": "//cdn.7tv.app/emote/h", "files": [{"name": "2x.webp", "format": "WEBP"}]}},
                        },
                    ]
                }).encode("utf-8"))
            if url == "https://7tv.io/v3/users/twitch/12345":
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            if url == "https://cdn.7tv.app/emote/stv_zw/2x.webp":
                return _FakeHttpResponse(_VALID_WEBP)
            if url == "https://cdn.example/bits/cheer/dark/animated/100/2.gif":
                return _FakeHttpResponse(_VALID_GIF)
            raise AssertionError(f"Unexpected URL requested: {url}")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            src = root / "in.json"
            dst1 = root / "out1.json"
            dst2 = root / "out2.json"
            cache_dir = root / "cache"
            src.write_text(json.dumps(self._sample_chat_root()), encoding="utf-8")

            with patch.object(chat_assets, "_open_request", side_effect=fake_open_request):
                counts1 = chat_assets.prepare_embedded_chat_json(str(src), str(dst1), cache_dir=str(cache_dir))

            self.assertEqual(counts1, {"badges": 2, "first_party": 2, "third_party": 2, "bits": 1})
            out1 = json.loads(dst1.read_text(encoding="utf-8"))
            emb = out1["embeddedData"]

            badges_by_name = {b["name"]: b["versions"] for b in emb["twitchBadges"]}
            self.assertEqual(set(badges_by_name.keys()), {"vip", "subscriber"})
            self.assertEqual(badges_by_name["subscriber"]["0"]["title"], "Channel Sub")
            self.assertEqual(base64.b64decode(badges_by_name["subscriber"]["0"]["bytes"]), _VALID_PNG_CHAN)

            first_by_id = {e["id"]: e for e in emb["firstParty"]}
            self.assertEqual(first_by_id["emotesv2_missing2x"]["imageScale"], 1)
            self.assertEqual(first_by_id["305954156"]["imageScale"], 2)

            third_by_name = {e["name"]: e for e in emb["thirdParty"]}
            self.assertEqual(set(third_by_name.keys()), {"KEKL", "StvZW"})
            self.assertEqual(third_by_name["KEKL"]["id"], "b1")
            self.assertTrue(third_by_name["StvZW"]["isZeroWidth"])

            self.assertEqual(len(emb["twitchBits"]), 1)
            self.assertEqual(emb["twitchBits"][0]["prefix"], "Cheer")
            self.assertIn("100", emb["twitchBits"][0]["tierList"])

            calls_before_second = len(calls)
            with patch.object(chat_assets, "_open_request", side_effect=fake_open_request):
                counts2 = chat_assets.prepare_embedded_chat_json(str(src), str(dst2), cache_dir=str(cache_dir))

            self.assertEqual(counts2, {"badges": 2, "first_party": 2, "third_party": 2, "bits": 1})
            second_urls = [u for u, _ in calls[calls_before_second:]]
            self.assertNotIn("https://cdn.example/badges/vip.png", second_urls)
            self.assertNotIn("https://cdn.betterttv.net/emote/b1/2x", second_urls)
            self.assertNotIn("https://cdn.7tv.app/emote/stv_zw/2x.webp", second_urls)
            self.assertNotIn("https://api.betterttv.net/3/cached/emotes/global", second_urls)

    def test_resilient_when_all_network_endpoints_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            src = root / "in.json"
            dst = root / "out.json"
            cache_dir = root / "cache"
            src.write_text(json.dumps(self._sample_chat_root()), encoding="utf-8")

            with patch.object(chat_assets, "_open_request", side_effect=urllib.error.URLError("offline")):
                counts = chat_assets.prepare_embedded_chat_json(str(src), str(dst), cache_dir=str(cache_dir))

            self.assertEqual(counts, {"badges": 0, "first_party": 0, "third_party": 0, "bits": 0})
            out = json.loads(dst.read_text(encoding="utf-8"))
            self.assertEqual(out["embeddedData"], {"thirdParty": [], "firstParty": [], "twitchBadges": [], "twitchBits": []})

    def test_open_request_falls_back_direct_when_proxy_errors(self):
        attempts = []

        class _ProxyFirstOpener:
            def __init__(self, is_direct):
                self._direct = is_direct

            def open(self, req, timeout=15):
                attempts.append(self._direct)
                if not self._direct:
                    raise urllib.error.URLError("proxy down")
                return _FakeHttpResponse(b"ok")

        def fake_build_opener(handler):
            return _ProxyFirstOpener(handler.proxies == {})

        req = chat_assets.urllib.request.Request("https://example.com/test")
        with patch.object(chat_assets.urllib.request, "build_opener", side_effect=fake_build_opener):
            with chat_assets._open_request(req, timeout=5, proxy="http://127.0.0.1:2080") as resp:
                self.assertEqual(resp.read(), b"ok")

        self.assertEqual(attempts, [False, True])


if __name__ == "__main__":
    unittest.main()
