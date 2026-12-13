"""Twitch live chat capture, TwitchDownloader JSON conversion, and video compositing.
"""

from lib.i18n import tr

import asyncio
import json
import logging
import math
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from collections import deque
from datetime import datetime, timezone
from itertools import chain

if __package__:
    from .chat_assets import prepare_embedded_chat_json
    from .connection_policy import redact_proxy_credentials
else:
    from chat_assets import prepare_embedded_chat_json
    from connection_policy import redact_proxy_credentials

from lib.app_paths import data_dir, find_external_tool

logger = logging.getLogger("stream_chat_recorder.chat")

# Universal Windows subprocess silent runner (eliminates all console window flashing)
if sys.platform == "win32" and not getattr(subprocess, "_vodrecovery_silent_patched", False):
    subprocess._vodrecovery_silent_patched = True
    _orig_popen = subprocess.Popen
    CREATE_NO_WINDOW = 0x08000000

    class SilentPopen(_orig_popen):
        def __init__(self, *args, **kwargs):
            cmd_target = ""
            if args and args[0]:
                cmd_target = str(args[0][0] if isinstance(args[0], (list, tuple)) else args[0]).lower()
            elif "args" in kwargs and kwargs["args"]:
                a = kwargs["args"]
                cmd_target = str(a[0] if isinstance(a, (list, tuple)) else a).lower()

            is_gui_app = any(g in cmd_target for g in ("explorer", "vlc", "wmplayer"))
            if not is_gui_app:
                kwargs["creationflags"] = kwargs.get("creationflags", 0) | CREATE_NO_WINDOW
                si = kwargs.get("startupinfo")
                if si is None:
                    si = subprocess.STARTUPINFO()
                if not si.dwFlags & subprocess.STARTF_USESHOWWINDOW:
                    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                    si.wShowWindow = subprocess.SW_HIDE
                kwargs["startupinfo"] = si

            super().__init__(*args, **kwargs)

    subprocess.Popen = SilentPopen


def _open_url(req, timeout, proxy=None):
    """Open an HTTP request respecting an explicit proxy URL or empty-string direct bypass."""
    if proxy == "":
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(req, timeout=timeout)
    if proxy:
        proxy_url = f"http://{proxy[0]}:{proxy[1]}" if isinstance(proxy, (tuple, list)) else str(proxy)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def get_twitch_user_info(channel_login, proxy=None):
    """Fetch user id and display name via Twitch GQL."""
    clean_login = channel_login.lower().lstrip("#")
    query = """
    query GetUser($login: String!) {
      user(login: $login) {
        id
        login
        displayName
      }
    }
    """
    payload = json.dumps({"query": query, "variables": {"login": clean_login}}).encode("utf-8")
    req = urllib.request.Request(
        "https://gql.twitch.tv/gql",
        data=payload,
        headers={"Client-Id": "kimne78kx3ncx6brgo4mv6wki5h1ko", "Content-Type": "application/json"}
    )

    try:
        with _open_url(req, 10, proxy=proxy) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            u = data.get("data", {}).get("user")
            if u:
                return int(u["id"]), u["displayName"]
    except Exception as e:
        logger.warning(f"Could not fetch user info for {channel_login}: {redact_proxy_credentials(str(e))}")
    return None, clean_login


def parse_irc_tags(tag_str):
    """Parse raw IRCv3 tag string into a dict."""
    tags = {}
    if not tag_str:
        return tags
    for item in tag_str.split(";"):
        if "=" in item:
            k, v = item.split("=", 1)
            tags[k] = v.replace(r"\s", " ").replace(r"\:", ";") if v else ""
        else:
            tags[item] = ""
    return tags


def parse_irc_badges(badges_tag):
    """Convert 'badges=subscriber/12,vip/1' into TwitchDownloader user_badges list."""
    if not badges_tag:
        return []
    res = []
    for part in badges_tag.split(","):
        if "/" in part:
            b_id, b_ver = part.split("/", 1)
            res.append({"_id": b_id, "version": b_ver})
    return res


def parse_irc_line(raw_line):
    """Parse a single Twitch IRC line into component dict."""
    line = raw_line.strip()
    if not line:
        return None
    tags = {}
    if line.startswith("@"):
        tag_end = line.find(" ")
        if tag_end != -1:
            tags = parse_irc_tags(line[1:tag_end])
            line = line[tag_end + 1:].strip()

    prefix = ""
    if line.startswith(":"):
        p_end = line.find(" ")
        if p_end != -1:
            prefix = line[1:p_end]
            line = line[p_end + 1:].strip()

    parts = line.split(" ", 2)
    command = parts[0] if len(parts) > 0 else ""
    channel = parts[1] if len(parts) > 1 else ""
    text = ""
    if len(parts) > 2:
        text = parts[2]
        if text.startswith(":"):
            text = text[1:]

    sender = ""
    if "!" in prefix:
        sender = prefix.split("!", 1)[0]
    elif prefix:
        sender = prefix

    return {
        "tags": tags,
        "prefix": prefix,
        "sender": sender,
        "command": command,
        "channel": channel.lstrip("#"),
        "text": text,
        "local_time": time.time(),
        "local_monotonic": time.monotonic(),
    }


class TwitchLiveChatRecorder:
    """Records live Twitch IRC chat in background daemon thread into a raw JSONL file."""

    def __init__(self, channel, raw_log_path, proxy=None, session_id=None, clock_origin=None, *, status_callback=None):
        self.channel = channel.lower().lstrip("#")
        self.raw_log_path = raw_log_path
        self.proxy = proxy
        self.session_id = session_id
        self.capture_id = uuid.uuid4().hex
        self._external_clock_origin = None
        if clock_origin is not None:
            if not isinstance(clock_origin, dict):
                raise ValueError("Chat capture clock origin must be an object")
            origin_wall = _unix_time(clock_origin.get("wall_time"))
            origin_monotonic = _finite_number(clock_origin.get("monotonic_time"))
            if origin_wall is None or origin_monotonic is None:
                raise ValueError("Chat capture clock origin must contain finite clock values")
            self._external_clock_origin = {"wall_time": origin_wall,
                                           "monotonic_time": origin_monotonic}
        self._clock_origin = dict(self._external_clock_origin) if self._external_clock_origin else None
        self.stop_requested = threading.Event()
        self.thread = None
        self.start_wall_time = None
        self.stop_wall_time = None
        self.messages_count = 0
        self.saved_messages_count = 0
        self._status_callback = status_callback
        self._status_state = "connecting"
        self._status_archive = "unknown"
        self._last_status = None
        self._last_status_time = 0.0
        self._loop = None
        self._capture_task = None
        self._direct_mode_requested = threading.Event()
        self._mode_change_loop = None
        self._mode_change_event = None
        self._proxy_connect_task = None

        # Dedicated permanent backup path in logs/raw_chats/
        try:
            backup_dir = data_dir() / "logs" / "raw_chats"
            os.makedirs(backup_dir, exist_ok=True)
            log_fname = os.path.basename(raw_log_path) if raw_log_path else f"{self.channel}_chat.raw.jsonl"
            self.backup_raw_log_path = os.path.join(backup_dir, log_fname)
        except Exception as exc:
            logger.error("Could not create permanent chat archive: %s", exc)
            self.backup_raw_log_path = None

    def _publish_status(self, state=None, *, archive=None):
        """Report IRC readiness, successful message writes and archive availability."""
        if self._status_callback is None:
            return
        if state is not None:
            self._status_state = state
        if archive is not None:
            self._status_archive = archive
        snapshot = (self._status_state, self.saved_messages_count, self._status_archive)
        if snapshot == self._last_status:
            return
        now = time.monotonic()
        if self._last_status is not None:
            old_state, _, old_archive = self._last_status
            if (old_state == self._status_state and old_archive == self._status_archive
                    and now - self._last_status_time < 2.0):
                return
        self._last_status = snapshot
        self._last_status_time = now
        try:
            self._status_callback(*snapshot)
        except Exception:
            logger.debug("Chat status callback failed", exc_info=True)

    def start(self):
        if self.thread and self.thread.is_alive():
            raise RuntimeError("Chat recorder is already running")
        self.start_wall_time = time.time()
        self._clock_origin = (dict(self._external_clock_origin) if self._external_clock_origin else
                              {"wall_time": self.start_wall_time,
                               "monotonic_time": time.monotonic()})
        self.stop_requested.clear()
        self._publish_status("connecting", archive="unknown")
        self.thread = threading.Thread(target=self._run_loop, name=f"ChatRec-{self.channel}", daemon=True)
        self.thread.start()

    def stop(self, timeout=5.0):
        self.stop_requested.set()
        self.stop_wall_time = time.time()
        loop, task = self._loop, self._capture_task
        if loop and task:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass  # The capture thread already closed its event loop.
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=timeout)

    def request_direct_mode(self):
        """Switch this capture to direct networking without replacing its clock/logs.

        Safe to call from the video supervisor's thread, including before start.
        An established WebSocket observes the request on its next receive tick.
        """
        self._direct_mode_requested.set()
        loop, event = self._mode_change_loop, self._mode_change_event
        if loop is not None and event is not None:
            def wake_capture():
                event.set()
                # A proxy may be stuck before the WebSocket is established.
                # Cancel just that pending attempt, not a working receive loop.
                task = self._proxy_connect_task
                if task is not None:
                    task.cancel()
            try:
                loop.call_soon_threadsafe(wake_capture)
            except RuntimeError:
                pass  # Capture shutdown already closed this event loop.

    async def _wait_for_retry(self, seconds, using_proxy=False):
        """Back off without delaying a supervisor request to bypass the proxy."""
        event = self._mode_change_event
        event.clear()
        if using_proxy and self._direct_mode_requested.is_set():
            return
        try:
            await asyncio.wait_for(event.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    def _run_loop(self):
        try:
            import aiohttp
        except ImportError:
            logger.error("aiohttp required for live chat recording")
            self._publish_status("unavailable")
            return

        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            self._capture_task = loop.create_task(self._async_capture())
            loop.run_until_complete(self._capture_task)
        except asyncio.CancelledError:
            pass  # stop() also interrupts connection attempts and retry sleeps.
        except Exception as e:
            logger.warning(f"Chat capture loop stopped with exception: {e}")
        finally:
            self._capture_task = None
            self._loop = None
            loop.close()
            self._publish_status("stopped" if self.stop_requested.is_set() else "unavailable")

    async def _async_capture(self):
        import aiohttp

        if self._clock_origin is None:
            self._clock_origin = {"wall_time": time.time(),
                                  "monotonic_time": time.monotonic()}

        proxy_str = None
        if self.proxy:
            proxy_str = f"http://{self.proxy[0]}:{self.proxy[1]}" if isinstance(self.proxy, (tuple, list)) else str(self.proxy)

        active_proxy_str = proxy_str
        consecutive_proxy_fails = 0
        self._mode_change_loop = asyncio.get_running_loop()
        self._mode_change_event = asyncio.Event()

        url = "wss://irc-ws.chat.twitch.tv:443"
        backoff = 2

        # Ensure parent dir exists
        log_files = []
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.raw_log_path)), exist_ok=True)
            log_files.append(open(self.raw_log_path, "a", encoding="utf-8", buffering=1))
        except Exception as e:
            logger.warning(f"Could not open primary chat log {self.raw_log_path}: {e}")

        if (self.backup_raw_log_path and
                os.path.normcase(os.path.abspath(self.backup_raw_log_path)) !=
                os.path.normcase(os.path.abspath(self.raw_log_path))):
            try:
                os.makedirs(os.path.dirname(os.path.abspath(self.backup_raw_log_path)), exist_ok=True)
                log_files.append(open(self.backup_raw_log_path, "a", encoding="utf-8", buffering=1))
            except Exception as e:
                logger.warning(f"Could not open backup chat log {self.backup_raw_log_path}: {e}")
        self._publish_status("connecting", archive="ok" if log_files else "unavailable")

        def _write_all(json_str):
            line = json_str + "\n"
            saved = False
            for lf in list(log_files):
                try:
                    if lf.write(line) != len(line):
                        raise OSError("Incomplete chat archive write")
                    saved = True
                except Exception as exc:
                    logger.error("Chat archive write failed for %s: %s", lf.name, exc)
                    log_files.remove(lf)
                    try:
                        lf.close()
                    except Exception:
                        pass
            if not log_files:
                self._publish_status(archive="unavailable")
            return saved

        try:
            while not self.stop_requested.is_set():
                if active_proxy_str and self._direct_mode_requested.is_set():
                    active_proxy_str = None
                    consecutive_proxy_fails = 0
                    backoff = 2
                    _write_all(json.dumps({"event": "DIRECT_MODE", "reason": "supervisor_request",
                                           "time": time.time(), "local_monotonic": time.monotonic(),
                                           "capture_id": self.capture_id, "session_id": self.session_id}))
                failure = None
                connected_at = None
                healthy = False

                def mark_healthy():
                    nonlocal healthy, consecutive_proxy_fails, backoff
                    if not healthy:
                        healthy = True
                        consecutive_proxy_fails = 0
                        backoff = 2

                try:
                    connector = aiohttp.TCPConnector()
                    async with aiohttp.ClientSession(connector=connector, trust_env=False) as session:
                        self._proxy_connect_task = asyncio.current_task() if active_proxy_str else None
                        # This timeout bounds the WebSocket CLOSE handshake,
                        # so a dead proxy cannot delay stop/direct transitions.
                        async with session.ws_connect(url, proxy=active_proxy_str, timeout=1.0) as ws:
                            self._proxy_connect_task = None
                            connected_at = time.monotonic()
                            await ws.send_str("CAP REQ :twitch.tv/tags twitch.tv/commands")
                            await ws.send_str("PASS SCHMOOPIIE")
                            nickname = f"justinfan{random.randint(10000, 99999)}"
                            await ws.send_str(f"NICK {nickname}")
                            await ws.send_str(f"JOIN #{self.channel}")

                            _write_all(json.dumps({
                                "event": "CONNECTED",
                                "channel": self.channel,
                                "time": time.time(),
                                "local_monotonic": time.monotonic(),
                                "capture_id": self.capture_id,
                                "session_id": self.session_id,
                                "clock_origin": self._clock_origin,
                                "connection_mode": "proxy" if active_proxy_str else "direct",
                            }))

                            while not self.stop_requested.is_set():
                                if active_proxy_str and self._direct_mode_requested.is_set():
                                    break
                                # Publish a pending count even if no new message arrives.
                                self._publish_status()
                                # A quiet channel is also usable if its connection
                                # stays up; a successful HTTP upgrade alone is not.
                                if time.monotonic() - connected_at >= 30.0:
                                    mark_healthy()
                                try:
                                    msg = await asyncio.wait_for(ws.receive(), timeout=1.0)
                                except asyncio.TimeoutError:
                                    continue

                                if msg.type == aiohttp.WSMsgType.TEXT:
                                    # A WebSocket frame can contain several IRC lines.
                                    for raw in msg.data.splitlines():
                                        if raw.startswith("PING"):
                                            await ws.send_str("PONG" + raw[4:])
                                            continue
                                        parsed = parse_irc_line(raw)
                                        if parsed:
                                            command = parsed["command"]
                                            target_channel = parsed["channel"].lower() == self.channel
                                            joined = command == "JOIN" and target_channel
                                            names_done = (command == "366" and
                                                          parsed["text"].split(" ", 1)[0].lstrip("#").lower() == self.channel)
                                            if joined or names_done or command in ("PRIVMSG", "USERNOTICE", "CLEARCHAT", "CLEARMSG"):
                                                mark_healthy()
                                            own_join = joined and parsed["sender"].lower() == nickname
                                            own_names = names_done and parsed["channel"].lower() == nickname
                                            room_message = target_channel and command in ("ROOMSTATE", "PRIVMSG", "USERNOTICE", "CLEARCHAT", "CLEARMSG")
                                            if own_join or own_names or room_message:
                                                self._publish_status("connected")
                                        if parsed and parsed["command"] in ("PRIVMSG", "USERNOTICE", "CLEARCHAT", "CLEARMSG"):
                                            parsed["capture_id"] = self.capture_id
                                            if self.session_id is not None:
                                                parsed["session_id"] = self.session_id
                                            saved = _write_all(json.dumps(parsed, ensure_ascii=False))
                                            if parsed["command"] in ("PRIVMSG", "USERNOTICE"):
                                                self.messages_count += 1
                                                if saved:
                                                    self.saved_messages_count += 1
                                                    self._publish_status()
                                elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.ERROR):
                                    failure = "Twitch chat WebSocket closed or reported an error"
                                    break
                except asyncio.CancelledError:
                    if self.stop_requested.is_set() or not (active_proxy_str and self._direct_mode_requested.is_set()):
                        raise
                    # request_direct_mode interrupted a pending proxy handshake.
                except Exception as e:
                    failure = redact_proxy_credentials(str(e))
                finally:
                    self._proxy_connect_task = None
                if self.stop_requested.is_set():
                    break
                self._publish_status("reconnecting")
                if active_proxy_str and self._direct_mode_requested.is_set():
                    continue  # An intentional route change is not a failure.
                if connected_at is not None and time.monotonic() - connected_at >= 30.0:
                    mark_healthy()
                using_proxy = bool(active_proxy_str)
                if using_proxy:
                    consecutive_proxy_fails += 1
                    if consecutive_proxy_fails >= 3:
                        logger.warning("Chat recorder: proxy connection failed 3 times, falling back to direct connection")
                        self.request_direct_mode()
                _write_all(json.dumps({
                    "event": "DISCONNECT", "error": failure or "Twitch chat connection ended",
                    "time": time.time(), "local_monotonic": time.monotonic(),
                    "capture_id": self.capture_id, "session_id": self.session_id,
                }))
                if not (using_proxy and self._direct_mode_requested.is_set()):
                    await self._wait_for_retry(min(backoff, 30), using_proxy=using_proxy)
                    backoff = min(backoff * 2, 60)
        finally:
            self._mode_change_loop = None
            self._mode_change_event = None
            self._proxy_connect_task = None
            _write_all(json.dumps({
                "event": "STOPPED",
                "time": time.time(),
                "local_monotonic": time.monotonic(),
                "capture_id": self.capture_id,
                "session_id": self.session_id,
                "total_messages": self.messages_count
            }))
            for lf in log_files:
                try:
                    lf.close()
                except Exception:
                    pass
            self._publish_status("stopped" if self.stop_requested.is_set() else "unavailable")


def get_7tv_zero_width_emotes(channel_id=None, proxy=None):
    """Returns set of known 7TV zero-width emote names for channel and global.
    Zero-width emotes overlay on the element preceding them. If sent at the start
    of a message without preceding text, TwitchDownloader draws them over the username.
    """
    zw_emotes = {
        'воздух', 'WitchHat', 'wave', 'GlueTime', 'GIMME', 'PumpkinHat', 'Lightning0',
        'Fog0', 'ZZZ', 'Clown', 'BONK', 'PrisonTime', 'ANTI', 'Explosion', 'Shyfingers',
        'SmartPhone', 'GunPoint', 'Overkill', 'Tomat0', 'Finger', 'PlagueMask', 'MLADY0',
        'venom0', 'based0', 'MOGGED', 'Spider0', 'RaveTime', 'WideRaveTime', 'WANTED',
        'BloodTime', 'Rain', 'Snow', 'Glasses', 'dealwithit', 'cvHazmat', 'cvMask'
    }
    if not channel_id:
        return zw_emotes

    url = f"https://7tv.io/v3/users/twitch/{channel_id}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})

    try:
        with _open_url(req, 4, proxy=proxy) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            emotes = data.get("emote_set", {}).get("emotes", [])
            for e in emotes:
                name = e.get("name")
                data_flags = e.get("data", {}).get("flags", 0)
                flags = e.get("flags", 0)
                if (data_flags & 256) or (flags & 256) or (flags == 1):
                    if name:
                        zw_emotes.add(name)
    except Exception:
        pass
    return zw_emotes


TWITCH_GLOBAL_EMOTES = {
    "NotLikeThis": "58765",
    "Kappa": "25",
    "KappaPride": "55338",
    "KappaRoss": "70433",
    "Keepo": "1902",
    "PogChamp": "305954156",
    "LUL": "425618",
    "BibleThump": "86",
    "ResidentSleeper": "245",
    "Kreygasm": "41",
    "WutFace": "28087",
    "4Head": "354",
    "DansGame": "33",
    "CoolCat": "58127",
    "BloodTrail": "69",
    "VoHiYo": "81274",
    "HeyGuys": "30259",
    "SMOrc": "52",
    "BabyRage": "22639",
    "TriHard": "120232",
    "cmonBruh": "84608",
    "Jebaited": "114836",
    "EleGiggle": "4339",
    "BrokeBack": "4057",
    "MingLee": "68856",
    "FailFish": "360",
    "FrankerZ": "65",
    "PJSalt": "36",
    "MrDestructoid": "28",
    "SeemsGood": "64138",
    "bleedPurple": "62835",
    "duDudu": "62834",
    "riPepperonis": "62836",
    "KomodoHype": "81273",
    "OSsloth": "81249",
    "GivePLZ": "112291",
    "TakeNRG": "112292",
    "CurseLit": "116625",
    "PowerUpL": "303255712",
    "PowerUpR": "303255713",
    "VirtualHug": "301696582",
    "SipSip": "305370215",
    "TearGlove": "305370216",
    "GunRun": "158474",
    "PunOko": "425617",
    "PartyTime": "305370214",
    "PopCorn": "305370213",
    "TwitchSings": "300854499",
    "Shush": "305370217",
    "BOP": "301428704"
}


def parse_and_build_fragments(text, emotes_tag=""):
    """Parse Twitch IRC emotes tag or detect known global Twitch emotes in text.
    Returns (emoticons_list, fragments_list) compatible with TwitchDownloader.
    """
    spans = []  # list of (start_idx, end_idx, emote_id)

    # 1. Parse official IRC tag if provided: format "58765:0-10,12-22/25:24-28"
    if emotes_tag:
        for part in str(emotes_tag).split("/"):
            if ":" in part:
                eid, ranges = part.split(":", 1)
                for r in ranges.split(","):
                    if "-" in r:
                        try:
                            s, e = r.split("-", 1)
                            s_int, e_int = int(s), int(e)
                            if 0 <= s_int <= e_int < len(text):
                                spans.append((s_int, e_int, str(eid)))
                        except ValueError:
                            pass

    # 2. Also check for known Twitch Global Emotes as whole words if not already tagged
    if TWITCH_GLOBAL_EMOTES:
        pattern = re.compile(r'\b(' + '|'.join(re.escape(k) for k in TWITCH_GLOBAL_EMOTES.keys()) + r')\b')
        for m in pattern.finditer(text):
            s_int = m.start()
            e_int = m.end() - 1
            word = m.group(1)
            eid = TWITCH_GLOBAL_EMOTES[word]
            # Check overlap with existing spans
            if not any(not (e_int < s or s_int > e) for s, e, _ in spans):
                spans.append((s_int, e_int, str(eid)))

    spans.sort(key=lambda x: x[0])

    emoticons = []
    fragments = []
    cur_pos = 0

    for s, e, eid in spans:
        if s > cur_pos:
            fragments.append({"text": text[cur_pos:s], "emoticon": None})
        emote_str = text[s:e + 1]
        fragments.append({
            "text": emote_str,
            "emoticon": {
                "emoticon_id": str(eid),
                "emoticon_set_id": ""
            }
        })
        emoticons.append({
            "_id": str(eid),
            "begin": s,
            "end": e
        })
        cur_pos = e + 1

    if cur_pos < len(text):
        fragments.append({"text": text[cur_pos:], "emoticon": None})

    if not fragments:
        fragments = [{"text": text, "emoticon": None}]

    return emoticons, fragments


def _finite_number(value):
    """Read persisted numbers without accepting booleans, NaN or infinities."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _unix_time(value):
    number = _finite_number(value)
    # Keep datetime.fromtimestamp() representable on Windows as well as POSIX.
    return number if number is not None and 0 <= number <= 253402300799 else None


def _monotonic_message_time(record, origin):
    if not isinstance(origin, dict):
        return None
    local_monotonic = _finite_number(record.get("local_monotonic"))
    origin_wall = _unix_time(origin.get("wall_time"))
    origin_monotonic = _finite_number(origin.get("monotonic_time"))
    if (local_monotonic is not None and origin_wall is not None
            and origin_monotonic is not None and local_monotonic >= origin_monotonic):
        return _unix_time(origin_wall + (local_monotonic - origin_monotonic))
    return None


def _estimate_large_clock_bias(samples):
    """Estimate a gross clock mismatch using consistent pairs across several messages."""
    if len(samples) < 5:
        return 0.0
    bias = statistics.median(difference for _, difference in samples)
    if abs(bias) < 60.0:
        return 0.0
    agreeing_times = [timestamp for timestamp, difference in samples if abs(difference - bias) <= 2.0]
    if len(agreeing_times) < max(5, 0.8 * len(samples)):
        return 0.0
    return bias if max(agreeing_times) - min(agreeing_times) >= 10.0 else 0.0


def resolve_raw_message_time(record, clock_origins=None):
    """Return (UTC timestamp, evidence source) from new and legacy chat records.

    Twitch's server clock is preferred over message receipt time. A capture's
    monotonic clock only normalizes receipt timestamps when the server tag is
    missing or invalid; it does not estimate the network delay or fix an
    already incorrect system clock at capture start.
    """
    if not isinstance(record, dict):
        return None, "missing"
    tags = record.get("tags")
    if not isinstance(tags, dict):
        tags = {}
    sent = tags.get("tmi-sent-ts")
    server_milliseconds = _finite_number(sent)
    if server_milliseconds is not None and server_milliseconds > 0 and server_milliseconds.is_integer():
        server_time = _unix_time(server_milliseconds / 1000.0)
        if server_time is not None:
            return server_time, "twitch_server"

    capture_id = record.get("capture_id")
    origin = ((clock_origins or {}).get(capture_id)
              if isinstance(capture_id, str) else None)
    timestamp = _monotonic_message_time(record, origin)
    if timestamp is not None:
        return timestamp, "capture_monotonic"

    timestamp = _unix_time(record.get("local_time"))
    return (timestamp, "local_wall") if timestamp is not None else (None, "missing")


def convert_raw_chat_to_td_json(raw_log_path, output_json_path, streamer_login, streamer_id, start_wall_time,
                               duration_seconds, delay_seconds=8.0, proxy=None, strict_duration=False,
                               session_id=None, *, local_clock_origin=None, report_timing=None):
    """Convert raw JSONL chat log to TwitchDownloader-compatible JSON.
    delay_seconds accounts for viewer-side stream delay (default 8s).
    Preserves all messages, and labels deleted messages, timeouts and permanent bans.
    """
    if not os.path.exists(raw_log_path):
        return None

    zw_emotes = get_7tv_zero_width_emotes(streamer_id, proxy=proxy)

    raw_messages = []
    clear_msgs = set()
    user_bans = []
    clock_origins = {}
    timestamp_sources = {}
    clock_pairs = []

    with open(raw_log_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue

            if not isinstance(rec, dict):
                continue
            # New sessions are isolated even when an interrupted launch reused
            # a filename. Legacy JSONL without session IDs remains readable.
            if session_id is not None and rec.get("session_id") not in (None, session_id):
                continue
            capture_id = rec.get("capture_id")
            origin = rec.get("clock_origin")
            if isinstance(capture_id, str) and isinstance(origin, dict):
                clock_origins[capture_id] = origin

            cmd = rec.get("command")
            tags = rec.get("tags")
            if not isinstance(tags, dict):
                tags = {}
            room_id = tags.get("room-id")
            if room_id and (not streamer_id or streamer_id == 0):
                try:
                    streamer_id = int(room_id)
                except Exception:
                    pass
            msg_time, timestamp_source = resolve_raw_message_time(rec, clock_origins)
            if msg_time is None:
                continue
            timestamp_sources[timestamp_source] = timestamp_sources.get(timestamp_source, 0) + 1

            if cmd in ("PRIVMSG", "USERNOTICE"):
                raw_messages.append({
                    "rec": rec,
                    "tags": tags,
                    "msg_time": msg_time,
                    "timestamp_source": timestamp_source,
                })
                if session_id is not None and rec.get("session_id") == session_id and timestamp_source == "twitch_server":
                    receipt = _monotonic_message_time(rec, local_clock_origin)
                    if receipt is not None:
                        clock_pairs.append((msg_time, receipt - msg_time))
            elif cmd == "CLEARMSG":
                target_id = tags.get("target-msg-id")
                if target_id:
                    clear_msgs.add(target_id)
            elif cmd == "CLEARCHAT":
                target_user = rec.get("text", "").lower().strip()
                if target_user:
                    user_bans.append({
                        "user": target_user,
                        "duration": tags.get("ban-duration"),
                        "msg_time": msg_time,
                        "timestamp_source": timestamp_source,
                    })

    clock_bias = _estimate_large_clock_bias(clock_pairs)
    if clock_bias:
        start_wall_time -= clock_bias
        for item in chain(raw_messages, user_bans):
            if item["timestamp_source"] != "twitch_server":
                item["msg_time"] -= clock_bias
        if report_timing is not None:
            report_timing(f"Adjusted locally estimated video start by {-clock_bias:+.3f}s using Twitch timestamps.")

    # Map bans and timeouts to the offending message
    ban_badges = {}
    for ban in user_bans:
        target_user = ban["user"]
        ban_time = ban["msg_time"]
        dur = ban["duration"]

        if dur:
            try:
                sec = int(dur)
                if sec >= 86400:
                    dur_str = tr('{0} ДН').format(sec // 86400)
                elif sec >= 3600:
                    dur_str = tr('{0} ЧАС').format(sec // 3600)
                elif sec >= 60:
                    dur_str = tr('{0} МИН').format(sec // 60)
                else:
                    dur_str = tr('{0} СЕК').format(sec)
                badge = tr('(🟡 МУТ {0})').format(dur_str)
            except Exception:
                badge = tr("(🟡 МУТ)")
        else:
            badge = tr("(🚫 ПЕРМАНЕНТНЫЙ БАН)")

        # Find latest message by this user before or around ban_time
        candidate_id = None
        for item in raw_messages:
            sender = (item["rec"].get("sender") or item["tags"].get("display-name") or "").lower()
            if sender == target_user and item["msg_time"] <= ban_time + 2.0:
                m_id = item["tags"].get("id")
                if m_id:
                    candidate_id = m_id
        if candidate_id:
            ban_badges[candidate_id] = badge

    # Map single message deletions that aren't already marked as ban/timeout
    for del_id in clear_msgs:
        if del_id not in ban_badges:
            ban_badges[del_id] = tr("(🗑️ УДАЛЕНО)")

    def _extract_comments_for_start(base_start):
        found = []
        seen = set()
        for item in raw_messages:
            rec = item["rec"]
            tags = item["tags"]
            msg_time = item["msg_time"]

            msg_id = tags.get("id") or f"msg_{rec.get('local_time')}_{random.randint(1000, 9999)}"
            if msg_id in seen:
                continue
            seen.add(msg_id)

            offset = msg_time - base_start - delay_seconds
            if offset < 0:
                continue
            if duration_seconds:
                if strict_duration and offset >= duration_seconds:
                    continue
                if not strict_duration and offset > duration_seconds + 30:
                    continue

            created_iso = datetime.fromtimestamp(msg_time, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            display_name = tags.get("display-name") or rec.get("sender") or "anonymous"
            user_id = tags.get("user-id") or "0"
            color = tags.get("color")
            if not color or not str(color).startswith("#") or len(str(color)) < 4:
                color = None
            badges = parse_irc_badges(tags.get("badges"))

            cmd = rec.get("command")
            raw_text = rec.get("text", "")
            emotes_tag = tags.get("emotes", "")

            notice_prefix = ""
            if cmd == "USERNOTICE":
                msg_type = (tags.get("msg-id") or "").lower()
                sys_msg = (tags.get("system-msg") or "").strip()
                user_text = raw_text.strip()

                if msg_type == "raid":
                    viewers = tags.get("msg-param-viewerCount") or "1"
                    raider = tags.get("msg-param-displayName") or tags.get("display-name") or display_name
                    notice_prefix = f"{viewers} raiders from {raider} have joined! "
                elif msg_type in ("sub", "resub", "subgift", "anonsubgift", "submysterygift", "giftpaidupgrade", "communitypayforward", "viewermilestone"):
                    if sys_msg:
                        notice_prefix = f"{sys_msg} "
                elif sys_msg and not user_text:
                    notice_prefix = f"{sys_msg} "

                if notice_prefix:
                    if not color:
                        color = "#9146FF"
                    if user_text:
                        emoticons, user_frags = parse_and_build_fragments(user_text, emotes_tag)
                        fragments = [{"text": notice_prefix, "emoticon": None}] + user_frags
                    else:
                        emoticons = []
                        fragments = [{"text": notice_prefix, "emoticon": None}]
                else:
                    emoticons, fragments = parse_and_build_fragments(raw_text, emotes_tag)
            else:
                emoticons, fragments = parse_and_build_fragments(raw_text, emotes_tag)

            if not fragments or not any(f.get("text") for f in fragments):
                continue

            # Prepend transparent padding so zero-width 7TV emotes don't render on top of username
            words = raw_text.split()
            if not notice_prefix and words and words[0] in zw_emotes:
                fragments.insert(0, {"text": "\u2800\u2800\u2800\u2800 ", "emoticon": None})

            # Append ban / timeout / deletion badge if applicable
            status_badge = ban_badges.get(msg_id)
            if status_badge:
                fragments.append({"text": f" {status_badge}", "emoticon": None})

            body_text = "".join(f["text"] for f in fragments)

            found.append({
                "_id": msg_id,
                "created_at": created_iso,
                "channel_id": str(streamer_id),
                "content_type": "video",
                "content_id": "1",
                "content_offset_seconds": round(offset, 3),
                "commenter": {
                    "display_name": display_name,
                    "_id": user_id,
                    "name": rec.get("sender") or display_name.lower()
                },
                "message": {
                    "body": body_text,
                    "fragments": fragments,
                    "user_color": color,
                    "user_badges": badges,
                    "emoticons": emoticons
                }
            })
        return found

    comments = _extract_comments_for_start(start_wall_time)
    logger.info("Chat timestamps for %s: %s; strict interval=%s", output_json_path,
                timestamp_sources, strict_duration)

    # An empty interval is valid (especially between multipart recordings).
    # Do not shift messages from another part into this video's timeline.

    if not comments:
        if raw_messages and report_timing is not None:
            timestamps = [item["msg_time"] for item in raw_messages]
            interval_start = start_wall_time + delay_seconds
            report_timing(f"Chat timing: {len(timestamps)} messages; timestamps "
                          f"{min(timestamps):.3f}–{max(timestamps):.3f}; video window starts at "
                          f"{interval_start:.3f} with duration {duration_seconds}s.")
        logger.warning(f"No comments matched video timeframe for {output_json_path}. Skipping JSON creation.")
        return None

    # Sort comments strictly by content_offset_seconds
    comments.sort(key=lambda c: c["content_offset_seconds"])

    if not streamer_id or streamer_id == 0:
        streamer_id = 12826

    root = {
        "FileInfo": {
            "Version": {"Major": 1, "Minor": 4, "Patch": 0},
            "CreatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "UpdatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        },
        "streamer": {
            "name": streamer_login,
            "login": streamer_login,
            "id": streamer_id
        },
        "video": {
            "title": f"Live Recording {streamer_login}",
            "id": "1",
            "start": 0,
            "end": int(duration_seconds) if duration_seconds else 3600,
            "length": int(duration_seconds) if duration_seconds else 3600
        },
        "comments": comments,
        "embeddedData": {
            "thirdParty": [],
            "firstParty": [],
            "twitchBadges": [],
            "twitchBits": []
        }
    }

    with open(output_json_path, "w", encoding="utf-8") as out_f:
        json.dump(root, out_f, ensure_ascii=False, indent=2)

    return output_json_path


def get_twitch_downloader_cli_path():
    return find_external_tool("TwitchDownloaderCLI")


_CPU_VCODEC_ARGS = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p", "-g", "60"]
_CPU_ENC_LABEL = "x264 (CPU)"


def _probe_video_encoder(encoder_name, ffmpeg_bin="ffmpeg", extra_args=None):
    """Probe whether FFmpeg can open and encode a tiny synthetic frame with encoder_name."""
    try:
        cflags = 0x08000000 if sys.platform == "win32" else 0
        cmd = [
            ffmpeg_bin, "-y", "-hide_banner", "-f", "lavfi", "-i", "nullsrc=s=256x256:d=0.04",
            "-c:v", encoder_name, *(extra_args or ()), "-f", "null", "-",
        ]
        p = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3, creationflags=cflags
        )
        return p.returncode == 0
    except Exception:
        return False


def is_nvenc_available(ffmpeg_bin="ffmpeg"):
    """Check if NVIDIA NVENC hardware encoder is available in FFmpeg."""
    return _probe_video_encoder("h264_nvenc", ffmpeg_bin=ffmpeg_bin)


def is_amf_available(ffmpeg_bin="ffmpeg"):
    """Check if AMD AMF hardware encoder is available in FFmpeg."""
    return _probe_video_encoder("h264_amf", ffmpeg_bin=ffmpeg_bin)


def is_qsv_available(ffmpeg_bin="ffmpeg"):
    """Check if Intel Quick Sync hardware encoder is available in FFmpeg."""
    return _probe_video_encoder("h264_qsv", ffmpeg_bin=ffmpeg_bin, extra_args=["-pix_fmt", "nv12"])


def select_video_encoder(ffmpeg_bin="ffmpeg"):
    """Pick the best available H.264 encoder: NVENC -> AMF -> QSV -> x264 CPU."""
    if is_nvenc_available(ffmpeg_bin):
        return (
            ["-c:v", "h264_nvenc", "-preset", "p3", "-cq", "19", "-pix_fmt", "yuv420p", "-g", "60"],
            tr("NVIDIA NVENC (GPU Ускорение)"),
            True,
        )
    if is_amf_available(ffmpeg_bin):
        return (
            ["-c:v", "h264_amf", "-quality", "balanced", "-rc", "cqp", "-qp_i", "20", "-qp_p", "20", "-pix_fmt", "yuv420p", "-g", "60"],
            tr("AMD AMF (GPU Ускорение)"),
            True,
        )
    if is_qsv_available(ffmpeg_bin):
        return (
            ["-c:v", "h264_qsv", "-preset", "fast", "-global_quality", "20", "-pix_fmt", "nv12", "-g", "60"],
            tr("Intel Quick Sync (GPU Ускорение)"),
            True,
        )
    return list(_CPU_VCODEC_ARGS), _CPU_ENC_LABEL, False


def get_priority_creationflag(priority="Normal"):
    """Convert priority string to Windows process creation flag with CREATE_NO_WINDOW."""
    if sys.platform != "win32":
        return 0
    CREATE_NO_WINDOW = 0x08000000
    p = str(priority).strip().lower()
    flag = subprocess.NORMAL_PRIORITY_CLASS
    if p in ("idle", "минимальный", "минимал"):
        flag = 0x00000040  # IDLE_PRIORITY_CLASS
    elif p in ("low", "низкий"):
        flag = subprocess.BELOW_NORMAL_PRIORITY_CLASS
    elif p in ("high", "высокий"):
        flag = subprocess.ABOVE_NORMAL_PRIORITY_CLASS
    elif p in ("extra high", "максимальный", "extra_high", "очень высокий", "очень_высокий"):
        flag = subprocess.HIGH_PRIORITY_CLASS
    return flag | CREATE_NO_WINDOW


_TD_ONLINE_FETCH_BLOCKED = False

_FETCH_FAILURE_MARKERS = (
    "getchatbadgesdata",
    "getbits",
    "getemotes",
    "getthirdpartyemotes",
    "fetchscaledimages",
    "fetching images",
    "httprequestexception",
    "aggregateexception",
    "argumentnullexception",
    "nullreferenceexception",
    "taskcanceledexception",
    "socketexception",
)

_NON_FETCH_FAILURE_MARKERS = (
    "json file does not exist",
    "filenotfoundexception",
    "directorynotfoundexception",
    "unauthorizedaccessexception",
    "jsonexception",
    "commandline",
)


def _is_online_asset_fetch_failure(output_lines, saw_render_progress):
    """Return True when TwitchDownloaderCLI likely crashed fetching remote chat assets."""
    joined = "\n".join(output_lines or ()).lower()
    if any(marker in joined for marker in _NON_FETCH_FAILURE_MARKERS) and "fetching images" not in joined:
        return False
    if not saw_render_progress:
        return True
    return any(marker in joined for marker in _FETCH_FAILURE_MARKERS)


def _format_error_summary(returncode, output_lines):
    """Build a concise multi-line diagnostic summary from captured CLI output."""
    lines = [line.strip() for line in (output_lines or ()) if line and line.strip()]
    if not lines:
        return f"exit code {returncode}"
    priority_lines = []
    for line in lines:
        low = line.lower()
        if any(tok in low for tok in ("unhandled exception", "exception", "--->", "twitchdownloader", "error")):
            if line not in priority_lines:
                priority_lines.append(line)
            if len(priority_lines) >= 4:
                break
    selected = priority_lines or lines[-4:]
    summary = " | ".join(selected)
    if len(summary) > 500:
        summary = summary[:497] + "..."
    return summary


def _run_chatrender_subprocess(cmd, priority):
    """Execute TwitchDownloaderCLI chatrender while streaming progress and capturing errors."""
    cflags = get_priority_creationflag(priority)
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0, creationflags=cflags)

    buf = b""
    last_pct = -1
    bar_len = 20
    saw_render_progress = False
    tail_lines = deque(maxlen=30)
    important_lines = []

    def _handle_line(line):
        nonlocal last_pct, saw_render_progress
        if not line:
            return
        if "Fetching Images" in line:
            tail_lines.append(line)
            if len(important_lines) < 12 and line not in important_lines:
                important_lines.append(line)
            sys.stdout.write("\r\033[96m  [1/2] Chat render: Loading emotes and badges...             \033[0m\n")
            sys.stdout.flush()
            return
        if "Rendering Video" in line:
            saw_render_progress = True
            m = re.search(r"Rendering Video\s+(\d+)%", line)
            if m:
                pct = int(m.group(1))
                if pct != last_pct:
                    last_pct = pct
                    filled = max(0, min(bar_len, int(bar_len * pct / 100.0)))
                    bar = "=" * filled + "-" * (bar_len - filled)
                    sys.stdout.write(f"\r\033[96m  [1/2] Chat render: [{bar}] {pct:3d}%\033[0m\n")
                    sys.stdout.flush()
            return
        tail_lines.append(line)
        low = line.lower()
        if any(k in low for k in ("exception", "error", "failed", "twitchdownloadercore")):
            if len(important_lines) < 12 and line not in important_lines:
                important_lines.append(line)

    try:
        while True:
            chunk = p.stdout.read(64)
            if not chunk:
                if buf:
                    _handle_line(buf.decode("utf-8", errors="replace").strip())
                    buf = b""
                break
            buf += chunk
            while b"\r" in buf or b"\n" in buf:
                idx_r = buf.find(b"\r")
                idx_n = buf.find(b"\n")
                indices = [i for i in (idx_r, idx_n) if i != -1]
                idx = min(indices)
                line = buf[:idx].decode("utf-8", errors="replace").strip()
                buf = buf[idx + 1:]
                _handle_line(line)
        p.wait()
    finally:
        if p.stdout is not None:
            try:
                p.stdout.close()
            except OSError:
                pass

    combined = list(important_lines)
    seen = set(combined)
    for line in tail_lines:
        if line not in seen:
            combined.append(line)
            seen.add(line)
    return p.returncode, combined[-30:], saw_render_progress


def render_chat_video(
    chat_json_path,
    output_mp4_path,
    width=380,
    height=1080,
    framerate=30,
    generate_mask=True,
    font_size=None,
    priority="Normal",
    outline=True,
    *,
    proxy=None,
    log_callback=None,
):
    """Run TwitchDownloaderCLI chatrender on the given chat JSON with automatic offline fallback."""
    global _TD_ONLINE_FETCH_BLOCKED
    cli_path = get_twitch_downloader_cli_path()
    if not cli_path:
        raise FileNotFoundError("TwitchDownloaderCLI.exe not found")

    ffmpeg_path = find_external_tool("ffmpeg")
    abs_out = os.path.abspath(output_mp4_path)
    out_stem, out_ext = os.path.splitext(abs_out)
    mask_path = f"{out_stem}_mask{out_ext}"

    def _emit_log(msg):
        if log_callback is not None:
            try:
                log_callback(msg)
            except Exception:
                pass

    def _remove_stale_render_outputs():
        for stale_path in (abs_out, mask_path):
            if stale_path and os.path.isfile(stale_path):
                try:
                    os.remove(stale_path)
                except OSError:
                    pass

    def _has_valid_output():
        return os.path.isfile(abs_out) and os.path.getsize(abs_out) > 0

    def _build_cmd(input_json_path, *, offline=False):
        built = [
            cli_path, "chatrender",
            "-i", os.path.abspath(input_json_path),
            "-o", abs_out,
            "-w", str(width),
            "-h", str(height),
            "--framerate", str(framerate),
            "--collision", "Overwrite",
        ]
        if ffmpeg_path:
            built.extend(["--ffmpeg-path", ffmpeg_path])
        if outline:
            built += ["--outline", "true", "--outline-size", "2"]
        else:
            built += ["--outline", "false"]
        if font_size:
            built += ["--font-size", str(font_size)]
        if generate_mask:
            built += ["--background-color", "#00000000", "--generate-mask"]
        else:
            built += ["--background-color", "#111111"]
        if offline and "--offline" not in built:
            built += ["--offline"]
        return built

    def _finish_success():
        bar_len = 20
        sys.stdout.write(f"\r\033[92m  [1/2] Chat render complete: [{'=' * bar_len}] 100%\033[0m                  \n")
        sys.stdout.flush()
        return True

    print(tr('\x1b[94m  [1/2] Rendering chat overlay ({0}x{1} @ {2}fps | Приоритет: {3})...\x1b[0m').format(width, height, framerate, priority))

    if not _TD_ONLINE_FETCH_BLOCKED:
        cmd = _build_cmd(chat_json_path, offline=False)
        rc, output_lines, saw_render_progress = _run_chatrender_subprocess(cmd, priority)
        if rc == 0 and _has_valid_output():
            return _finish_success()

        summary = _format_error_summary(rc, output_lines)
        if not _is_online_asset_fetch_failure(output_lines, saw_render_progress):
            logger.error("chatrender failed (code %s): %s", rc, summary)
            _emit_log(f"chatrender failed (code {rc}): {summary}")
            if log_callback is None:
                print(f"\n\033[91m  [1/2] Chat render failed (code {rc}): {summary}\033[0m")
            return False

        _TD_ONLINE_FETCH_BLOCKED = True
        logger.info("chatrender online fetch failed (code %s): %s", rc, summary)
        _emit_log(f"TwitchDownloaderCLI online fetch failed (code {rc}): {summary}")
        msg = "TwitchDownloaderCLI online asset fetch failed; embedding badges/emotes via Python and retrying offline."
        logger.info(msg)
        if log_callback is not None:
            _emit_log(f"[1/2] {msg}")
        else:
            print(f"\033[93m  [1/2] {msg}\033[0m")
    else:
        _emit_log("Using Python-embedded chat assets and TwitchDownloaderCLI offline mode.")

    _remove_stale_render_outputs()
    with tempfile.TemporaryDirectory(prefix="scr_chat_embed_") as tmp_dir:
        embedded_json = os.path.join(tmp_dir, "embedded_chat.json")
        prepare_embedded_chat_json(
            chat_json_path,
            embedded_json,
            proxy=proxy,
            log_callback=_emit_log,
        )
        offline_cmd = _build_cmd(embedded_json, offline=True)
        rc_off, off_lines, _ = _run_chatrender_subprocess(offline_cmd, priority)

    if rc_off == 0 and _has_valid_output():
        return _finish_success()

    off_summary = _format_error_summary(rc_off, off_lines)
    logger.error("Offline chatrender failed (code %s): %s", rc_off, off_summary)
    _emit_log(f"Offline chatrender failed (code {rc_off}): {off_summary}")
    if log_callback is None:
        print(f"\n\033[91m  [1/2] Offline chatrender failed (code {rc_off}): {off_summary}\033[0m")
    return False


def sanitize_mpegts_timestamps(file_path: str):
    """Detect and sanitize corrupted MPEG-TS PTS timestamps in recorded streams.
    Prevents FFmpeg from freezing or dropping frames when live broadcast ads or discontinuities spike PTS.

    Returns the original path when no repair is needed, otherwise a temporary
    repaired copy which the caller must remove. Never modifies the recording.
    """
    if not file_path or not os.path.isfile(file_path):
        return file_path
    repaired_path = None
    repaired = None
    try:
        with open(file_path, "rb") as f:
            probe = f.read(188 * 3)
            # Check packet framing before interpreting bytes as PES headers.
            # MP4, M2TS and unknown formats are left to FFmpeg's demuxer.
            if len(probe) < 188 * 3 or any(probe[i] != 0x47 for i in (0, 188, 376)):
                return file_path
            f.seek(0)
            fixed = 0
            block_start = 0
            # Scan bounded, packet-aligned blocks; a multi-hour recording must
            # not require a bytearray as large as the complete video.
            while data := f.read(188 * 4096):
                idx = data.find(b"\x00\x00\x01\xe0")
                while idx != -1:
                    packet_start = (idx // 188) * 188
                    packet_end = packet_start + 188
                    valid = packet_end <= len(data) and idx + 19 <= packet_end
                    if valid:
                        control = (data[packet_start + 3] >> 4) & 3
                        payload_offset = 4 if control == 1 else (5 + data[packet_start + 4] if control == 3 else 188)
                        valid = (data[packet_start] == 0x47 and
                                 bool(data[packet_start + 1] & 0x40) and
                                 not (data[packet_start + 3] & 0xC0) and
                                 idx == packet_start + payload_offset)
                    if not valid:
                        idx = data.find(b"\x00\x00\x01\xe0", idx + 4)
                        continue
                    flags = data[idx + 7]
                    header_len = data[idx + 8]
                    if ((data[idx + 6] & 0xC0) == 0x80 and
                            (flags & 0xc0) == 0xc0 and header_len >= 10 and
                            (data[idx + 9] & 0xF1) == 0x31 and
                            (data[idx + 14] & 0xF1) == 0x11 and
                            all(data[idx + n] & 1 for n in (11, 13, 16, 18))):
                        pts_bytes = data[idx + 9:idx + 14]
                        dts_bytes = data[idx + 14:idx + 19]
                        pts = (((pts_bytes[0] >> 1) & 0x07) << 30) | (pts_bytes[1] << 22) | (((pts_bytes[2] >> 1) & 0x7f) << 15) | (pts_bytes[3] << 7) | ((pts_bytes[4] >> 1) & 0x7f)
                        dts = (((dts_bytes[0] >> 1) & 0x07) << 30) | (dts_bytes[1] << 22) | (((dts_bytes[2] >> 1) & 0x7f) << 15) | (dts_bytes[3] << 7) | ((dts_bytes[4] >> 1) & 0x7f)
                        # PTS and DTS wrap at 33 bits; wrapping is not corruption.
                        diff = (((pts - dts + (1 << 32)) % (1 << 33)) - (1 << 32)) / 90000.0
                        if diff > 2.0 or diff < -2.0:
                            if repaired is None:
                                fd, repaired_path = tempfile.mkstemp(prefix="vodrecovery_timestamps_", suffix=".ts")
                                os.close(fd)
                                shutil.copyfile(file_path, repaired_path)
                                repaired = open(repaired_path, "r+b")
                            new_pts = bytearray(dts_bytes)
                            new_pts[0] = (new_pts[0] & 0x0F) | 0x30
                            repaired.seek(block_start + idx + 9)
                            repaired.write(new_pts)
                            fixed += 1
                    idx = data.find(b"\x00\x00\x01\xe0", idx + 4)
                block_start += len(data)
            if fixed > 0:
                logger.info("Sanitized %s PTS timestamps in a temporary copy of %s", fixed, file_path)
                repaired.close()
                repaired = None
                return repaired_path
    except Exception as e:
        logger.warning(f"Error checking timestamps for {file_path}: {e}")
        if repaired is not None:
            repaired.close()
            repaired = None
        if repaired_path:
            try:
                os.remove(repaired_path)
            except OSError:
                pass
    finally:
        if repaired is not None:
            repaired.close()
    return file_path


def build_composite_filter(
    layout="overlay",
    *,
    target_width=None,
    target_height=None,
    overlay_x=None,
    overlay_y=None,
    opacity=None,
    chat_width=None,
    chat_height=None,
    has_mask=False,
):
    """Build FFmpeg filter_complex keeping the full-frame stream in yuv420p."""
    tw = int(target_width) if (target_width and target_width > 0) else 1920
    th = int(target_height) if (target_height and target_height > 0) else 1080
    norm_filter = f"[0:v]scale={tw}:{th},format=yuv420p[v_norm];"

    if layout == "overlay":
        cw = str(chat_width) if (chat_width and chat_width > 0) else "380"
        ch = str(chat_height) if (chat_height and chat_height > 0) else "720"
        x_expr = str(overlay_x) if overlay_x is not None else f"W-{cw}-20"
        y_expr = str(overlay_y) if overlay_y is not None else "20"
        has_backing = (opacity is not None and opacity > 0)
        if has_mask:
            chat_prep = "[1:v][2:v]alphamerge,tpad=stop_mode=clone:stop=-1[chat];"
        else:
            chat_prep = "[1:v]tpad=stop_mode=clone:stop=-1[chat];"
        chat_node = "[chat]"

        if has_backing:
            alpha = round(max(0.01, min(1.0, float(opacity) / 100.0)), 2)
            # True neutral-density shading: scale Y and (U-128, V-128) equally to keep hue intact.
            dim_factor = round(max(0.15, 1.0 - (alpha * 0.75)), 3)
            crop_x = f"in_w-{cw}-20" if overlay_x is None else str(overlay_x)
            crop_y = "20" if overlay_y is None else str(overlay_y)
            return (
                f"{norm_filter}"
                f"[v_norm]split=2[base_orig][to_dim];"
                f"[to_dim]crop=w='min(in_w-x,{cw})':h='min(in_h-y,{ch})':x='{crop_x}':y='{crop_y}',"
                f"lutyuv=y=val*{dim_factor}:u=(val-128)*{dim_factor}+128:v=(val-128)*{dim_factor}+128[dimmed];"
                f"{chat_prep}"
                f"[dimmed]{chat_node}overlay=0:0:shortest=1:format=yuv420[chat_box];"
                f"[base_orig][chat_box]overlay={x_expr}:{y_expr}:shortest=1:format=yuv420[out]"
            )
        return (
            f"{norm_filter}"
            f"{chat_prep}"
            f"[v_norm]{chat_node}overlay={x_expr}:{y_expr}:shortest=1:format=yuv420[out]"
        )

    if layout == "side":
        if chat_width and int(chat_width) > 0:
            cw_int = int(chat_width)
            return (
                f"[0:v]scale={tw}:{th},format=yuv420p,"
                f"pad=w={tw + cw_int}:h={th}:x=0:y=0:color=black[v_pad];"
                f"[1:v]scale={cw_int}:{th},tpad=stop_mode=clone:stop=-1[chat];"
                f"[v_pad][chat]overlay={tw}:0:shortest=1:format=yuv420[out]"
            )
        return (
            f"{norm_filter}"
            f"[1:v]tpad=stop_mode=clone:stop=-1[chat];"
            f"[v_norm][chat]hstack=inputs=2:shortest=1,format=yuv420p[out]"
        )

    raise ValueError(f"Unknown layout: {layout}")


def composite_chat_onto_video(video_path, chat_video_path, output_path, layout="overlay", mask_path=None, ffmpeg_bin="ffmpeg", overlay_x=None, overlay_y=None, opacity=None, chat_width=None, chat_height=None, total_duration=None, priority="Normal", target_width=None, target_height=None):
    """Merge chat video onto recorded stream video using ffmpeg with real-time percentage progress.
    layout:
      - 'overlay': overlays chat on video at (overlay_x, overlay_y) or top-right.
      - 'side': stacks video and chat side-by-side using hstack.
    """
    vcodec_args, enc_label, is_hardware = select_video_encoder(ffmpeg_bin)

    # Audio encoding args: re-encode to clean stereo AAC and resample discontinuities
    # so corrupt live stream ADTS headers and mono/stereo slate transitions never break the muxer.
    acodec_args = ["-c:a", "aac", "-b:a", "192k", "-ac", "2", "-af", "aresample=async=1"]

    has_mask = bool(layout == "overlay" and mask_path and os.path.isfile(mask_path))
    filter_str = build_composite_filter(
        layout,
        target_width=target_width,
        target_height=target_height,
        overlay_x=overlay_x,
        overlay_y=overlay_y,
        opacity=opacity,
        chat_width=chat_width,
        chat_height=chat_height,
        has_mask=has_mask,
    )

    cflags = get_priority_creationflag(priority)
    dur_target = float(total_duration) if (total_duration and total_duration > 0) else 0.0
    dur_str = f"{int(dur_target // 60):02d}:{int(dur_target % 60):02d}" if dur_target > 0 else "??"
    bar_len = 20

    def _run_pass(pass_source_path, pass_vcodec_args, pass_enc_label):
        cmd = [
            ffmpeg_bin, "-y", "-hide_banner",
            "-err_detect", "ignore_err",
            "-i", pass_source_path,
            "-i", chat_video_path,
        ]
        if has_mask:
            cmd.extend(["-i", mask_path])
        cmd.extend([
            "-filter_complex", filter_str,
            "-map", "[out]",
            "-map", "0:a?",
            "-fps_mode:v", "vfr",
            "-enc_time_base:v", "1/90000",
            *pass_vcodec_args,
            *acodec_args,
            "-progress", "pipe:1", "-nostats",
            output_path,
        ])
        print(tr('\x1b[94m  [2/2] Compositing chat onto video ({0} mode at X:{1}, Y:{2} | {3} | Приоритет: {4})...\x1b[0m').format(layout, overlay_x, overlay_y, pass_enc_label, priority))

        with tempfile.NamedTemporaryFile(
            mode="w+", encoding="utf-8", errors="replace",
            prefix=f"ffmpeg_comp_{os.getpid()}_", suffix=".log", delete=False,
        ) as err_f:
            err_log_path = err_f.name
            with subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=err_f,
                text=True, encoding="utf-8", errors="replace", creationflags=cflags,
            ) as p:
                speed_val = "1.0x"
                assert p.stdout is not None
                for line in p.stdout:
                    line = line.strip()
                    if line.startswith("speed="):
                        speed_val = line.split("=", 1)[1].strip()
                    elif line.startswith("out_time_us="):
                        try:
                            us = int(line.split("=", 1)[1])
                            sec = us / 1000000.0
                            cur_str = f"{int(sec // 60):02d}:{int(sec % 60):02d}"
                            if dur_target > 0:
                                pct = min(99.9, (sec / dur_target) * 100.0)
                                filled = max(0, min(bar_len, int(bar_len * pct / 100.0)))
                                bar = "=" * filled + "-" * (bar_len - filled)
                                sys.stdout.write(f"\r\033[94m  [2/2] Compositing: [{bar}] {pct:5.1f}% | {cur_str} / {dur_str} | {speed_val}\033[0m\n")
                            else:
                                sys.stdout.write(f"\r\033[94m  [2/2] Compositing: {cur_str} processed | {speed_val}\033[0m\n")
                            sys.stdout.flush()
                        except Exception:
                            pass
                p.stdout.close()
                returncode = p.wait()

        err_msg = ""
        if returncode != 0:
            try:
                with open(err_log_path, "r", encoding="utf-8", errors="replace") as ef:
                    err_lines = [l.strip() for l in ef.readlines() if l.strip()]
                    err_msg = "\n".join(err_lines[-10:])
            except Exception:
                pass
        try:
            if os.path.isfile(err_log_path):
                os.remove(err_log_path)
        except OSError:
            pass
        return returncode, err_msg

    # Sanitize MPEG-TS timestamps before FFmpeg composite (fixes PTS spikes
    # caused by broadcast ad segments), keeping the recording unchanged.
    source_path = sanitize_mpegts_timestamps(video_path) or video_path
    try:
        returncode, err_msg = _run_pass(source_path, vcodec_args, enc_label)
        if returncode != 0 and is_hardware:
            try:
                if os.path.isfile(output_path):
                    os.remove(output_path)
            except OSError:
                pass
            logger.warning("Hardware encoder %s failed (code %s): %s", enc_label, returncode, err_msg)
            print(tr("Аппаратный кодер ({0}) завершился с ошибкой (код {1}), переключаюсь на x264 (CPU)...").format(enc_label, returncode))
            returncode, err_msg = _run_pass(source_path, list(_CPU_VCODEC_ARGS), _CPU_ENC_LABEL)
    finally:
        if source_path != video_path:
            try:
                os.remove(source_path)
            except OSError as exc:
                logger.warning("Could not remove temporary timestamp copy %s: %s", source_path, exc)

    if returncode != 0:
        logger.error(f"FFmpeg composite failed (code {returncode}):\n{err_msg}")
        print(f"\n\033[91m  [2/2] Compositing failed (code {returncode}):\n{err_msg}\033[0m")
        return False

    sys.stdout.write(f"\r\033[92m  [2/2] Compositing complete: [{'=' * bar_len}] 100% | {dur_str} / {dur_str}\033[0m        \n")
    sys.stdout.flush()
    return True
