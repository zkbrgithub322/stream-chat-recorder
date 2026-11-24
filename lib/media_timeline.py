"""Optional HLS source-clock evidence without changing downloaded media.

PDT is defined by RFC 8216 section 4.3.2.6. FFmpeg normally rebases input
timestamps, so source and output PTS must never be subtracted directly. We
instead match encoded packet payloads and retain only token-free evidence.
"""
from __future__ import annotations

import copy
import json
import math
import os
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from urllib.parse import urljoin, urlparse


SOURCE_MARKER = "__VODRECOVERY_SOURCE__"
MAX_PLAYLIST_BYTES = 512 * 1024
MAX_MEDIA_BYTES = 2 * 1024 * 1024
PES_WRAP_SECONDS = (1 << 33) / 90000.0


def instrument_download_command(command):
    """Emit a private selected-format URL without suppressing normal recording."""
    result = list(command)
    if not any(SOURCE_MARKER in str(arg) for arg in result):
        result += ["--print", f"before_dl:{SOURCE_MARKER}%(url)j"]
    # --print defaults can otherwise simulate the download or hide progress.
    result += ["--no-simulate", "--no-quiet"]
    return result


def _finite(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def parse_hls_timeline(text, playlist_url):
    """Parse a bounded media playlist; unsupported layouts produce no anchor.

    PDT interpolation is restricted to a continuous sequence. A discontinuity
    clears the previous clock mapping until another explicit PDT is supplied.
    URLs returned here are ephemeral and must not be written to the journal.
    """
    if len(text.encode("utf-8")) > MAX_PLAYLIST_BYTES or not text.lstrip().startswith("#EXTM3U"):
        return []
    segments = []
    sequence = 0
    discontinuity = 0
    pdt = None
    duration = None
    gap = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith(("#EXT-X-STREAM-INF:", "#EXT-X-I-FRAME-STREAM-INF:",
                            "#EXT-X-MAP:", "#EXT-X-BYTERANGE:")):
            return []
        if line.startswith("#EXT-X-KEY:"):
            if "METHOD=NONE" not in line.partition(":")[2].split(","):
                return []
        elif line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            try:
                sequence = int(line.partition(":")[2])
                if sequence < 0:
                    return []
            except ValueError:
                return []
        elif line.startswith("#EXT-X-DISCONTINUITY-SEQUENCE:"):
            try:
                discontinuity = int(line.partition(":")[2])
                if discontinuity < 0:
                    return []
            except ValueError:
                return []
        elif line == "#EXT-X-DISCONTINUITY":
            discontinuity += 1
            pdt = None
        elif line.startswith("#EXT-X-PROGRAM-DATE-TIME:"):
            stamp = line.partition(":")[2]
            try:
                parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                # No guessed local timezone for incomplete server metadata.
                if parsed.tzinfo is None:
                    return []
                pdt = parsed.timestamp()
            except (ValueError, OverflowError, OSError):
                return []
        elif line.startswith("#EXTINF:"):
            duration = _finite(line.partition(":")[2].split(",")[0])
            if duration is None or not 0 < duration <= 120:
                return []
        elif line == "#EXT-X-GAP":
            gap = True
        elif not line.startswith("#"):
            if duration is None:
                return []
            url = urljoin(playlist_url, line)
            if urlparse(url).scheme not in ("http", "https"):
                return []
            if pdt is not None and not gap:
                segments.append({"url": url, "pdt": pdt, "duration": duration,
                                 "sequence": sequence, "discontinuity": discontinuity})
            if pdt is not None:
                pdt += duration
            sequence += 1
            duration = None
            gap = False
    return segments


def probe_media_prefix(data, ffprobe_bin="ffprobe", timeout=2.0):
    """Read only a bounded TS prefix and packet payload hashes; never a recording."""
    if len(data) < 188 * 3 or len(data) > MAX_MEDIA_BYTES:
        return None
    if any(data[position] != 0x47 for position in (0, 188, 376)):
        return None  # MP4 with a late moov atom, M2TS and unknown layouts: fallback.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".ts", delete=False) as stream:
            temporary = stream.name
            stream.write(data)
        flags = 0x08000000 if os.name == "nt" else 0
        result = subprocess.run([
            ffprobe_bin, "-v", "error", "-select_streams", "v:0",
            "-show_packets", "-show_streams", "-show_format",
            "-show_data_hash", "sha256", "-read_intervals", "%+#64",
            "-show_entries", "format=start_time:stream=start_time,codec_type:packet=pts_time,dts_time,data_hash",
            "-of", "json", temporary,
        ], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            encoding="utf-8", errors="replace", timeout=max(0.05, timeout), creationflags=flags)
        if result.returncode:
            return None
        raw = json.loads(result.stdout)
        start = _finite(raw.get("format", {}).get("start_time"))
        packets = []
        for packet in raw.get("packets", []):
            pts = _finite(packet.get("pts_time"))
            fingerprint = packet.get("data_hash")
            if pts is None or not isinstance(fingerprint, str) or not fingerprint.startswith("SHA256:"):
                continue
            packets.append({"pts": pts, "hash": fingerprint})
        if start is None or len(packets) < 4:
            return None
        return {"start_time": start, "packets": packets}
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    finally:
        if temporary:
            try:
                os.remove(temporary)
            except OSError:
                pass


def _wrapped_delta(end, start):
    return (end - start + PES_WRAP_SECONDS / 2) % PES_WRAP_SECONDS - PES_WRAP_SECONDS / 2


def derive_source_anchor(recorded, references):
    """Match four consecutive payloads and a constant relative PTS transform.

    Result UTC represents the existing FFmpeg playback timeline zero, which
    is its input format start_time (not necessarily its first video frame).
    Ambiguous matches in repeated/black video are intentionally rejected.
    """
    if (not recorded or _finite(recorded.get("start_time")) is None
            or len(recorded.get("packets", [])) < 4):
        return None
    target = recorded["packets"][:4]
    if any(_finite(packet.get("pts")) is None or not isinstance(packet.get("hash"), str)
           for packet in target):
        return None
    matches = []
    for reference in references:
        source = reference.get("media")
        if (not source or _finite(source.get("start_time")) is None
                or _finite(reference.get("pdt")) is None
                or _finite(reference.get("duration")) is None):
            continue
        packets = source["packets"]
        for index in range(len(packets) - len(target) + 1):
            candidate = packets[index:index + len(target)]
            if any(_finite(packet.get("pts")) is None for packet in candidate):
                continue
            if [p["hash"] for p in candidate] != [p["hash"] for p in target]:
                continue
            source_offsets = [_wrapped_delta(p["pts"], candidate[0]["pts"]) for p in candidate]
            recorded_offsets = [_wrapped_delta(p["pts"], target[0]["pts"]) for p in target]
            if any(abs(a - b) > 0.002 for a, b in zip(source_offsets, recorded_offsets)):
                continue
            # PDT labels the first sample, potentially audio. format.start_time
            # preserves that origin; the matched video packet may come later.
            within_segment = _wrapped_delta(candidate[0]["pts"], source["start_time"])
            within_recording = _wrapped_delta(target[0]["pts"], recorded["start_time"])
            if not -0.1 <= within_segment <= reference["duration"] + 0.1:
                continue
            if not -0.1 <= within_recording <= 2.0:
                continue
            origin = reference["pdt"] + within_segment - within_recording
            matches.append({
                "video_start_utc": origin,
                "method": "hls_pdt_packet_match",
                # Clock accuracy cannot be bounded from a playlist alone.
                "uncertainty_seconds": None,
                "warning": "Source UTC matched by media packets; server clock and PDT accuracy are unverified.",
                "evidence": {
                    "matched_video_packets": len(target),
                    "media_sequence": reference["sequence"],
                    "discontinuity_sequence": reference["discontinuity"],
                    "program_date_time_utc": reference["pdt"],
                    "source_format_start_pts": source["start_time"],
                    "source_matched_video_pts": candidate[0]["pts"],
                    "recorded_format_start_pts": recorded["start_time"],
                    "recorded_first_video_pts": target[0]["pts"],
                    "packet_fingerprint": target[0]["hash"],
                    "clock": "playlist_server_utc",
                    "packet_relative_PTS_tolerance_seconds": 0.002,
                    "limitation": "server_clock_and_PDT_accuracy_not_independently_verified",
                },
            })
    # A repeated packet sequence cannot establish which source instant was saved.
    if len(matches) != 1:
        return None
    return matches[0]


class SegmentTimingProbe:
    """Best-effort, bounded HLS metadata sampling for one recording attempt."""

    def __init__(self, output_path, ffprobe_bin="ffprobe", proxy=None, budget_seconds=12.0, direct=False):
        self.output_path = os.path.abspath(output_path)
        self.ffprobe_bin = ffprobe_bin
        self.proxy = proxy
        self.direct = bool(direct)
        self.budget_seconds = max(1.0, min(float(budget_seconds), 20.0))
        self._lock = threading.RLock()
        self._match_lock = threading.Lock()
        self._thread = None
        self._references = []
        self._state = {"status": "awaiting_source", "method": None}

    def _set_state(self, **values):
        with self._lock:
            self._state.update(values)

    def observe_log_line(self, line):
        position = line.find(SOURCE_MARKER)
        if position < 0:
            return False
        with self._lock:
            if self._thread is not None:
                return True
        # Always consume private markers, including malformed ones. Never pass
        # the signed playlist URL through to a GUI log or journal.
        try:
            url = json.loads(line[position + len(SOURCE_MARKER):].strip())
        except (ValueError, TypeError):
            self._set_state(status="unavailable", reason="invalid_source_marker")
            return True
        if not isinstance(url, str) or urlparse(url).scheme not in ("http", "https"):
            self._set_state(status="unavailable", reason="unsupported_source_url")
            return True
        with self._lock:
            if self._thread is not None:
                return True
            self._state = {"status": "sampling_source", "method": None}
            self._thread = threading.Thread(target=self._sample_source, args=(url,),
                                            name="MediaTimingProbe", daemon=True)
            self._thread.start()
        return True

    @staticmethod
    def _fetch_prefix(session, url, limit, deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        timeout = max(0.05, min(1.5, remaining))
        data = bytearray()
        with session.get(url, stream=True, timeout=(timeout, timeout), allow_redirects=False,
                         headers={"Range": f"bytes=0-{limit - 1}"}) as response:
            response.raise_for_status()
            if response.status_code not in (200, 206):
                return None
            for chunk in response.iter_content(chunk_size=32768):
                if time.monotonic() >= deadline:
                    return None
                if not chunk:
                    continue
                data.extend(chunk[:limit - len(data)])
                if len(data) >= limit:
                    break
        return bytes(data)

    def _sample_source(self, url):
        deadline = time.monotonic() + self.budget_seconds
        try:
            import requests
            with requests.Session() as session:
                if self.direct:
                    # requests otherwise rediscovers proxy environment/Windows
                    # settings, even when the recording already went direct.
                    session.trust_env = False
                    session.proxies.clear()
                elif self.proxy:
                    proxy_url = (f"http://{self.proxy[0]}:{self.proxy[1]}"
                                 if isinstance(self.proxy, (tuple, list)) else str(self.proxy))
                    session.proxies.update({"http": proxy_url, "https": proxy_url})
                    # Explicit configured proxy takes precedence over environment.
                    session.trust_env = False
                manifest = self._fetch_prefix(session, url, MAX_PLAYLIST_BYTES + 1, deadline)
                if not manifest or len(manifest) > MAX_PLAYLIST_BYTES:
                    self._set_state(status="unavailable", reason="playlist_unavailable_or_too_large")
                    return
                segments = parse_hls_timeline(manifest.decode("utf-8-sig"), url)
                if not segments:
                    self._set_state(status="unavailable", reason="playlist_has_no_supported_PDT_segments")
                    return
                references = []
                for segment in segments[-4:]:
                    if time.monotonic() >= deadline:
                        break
                    try:
                        prefix = self._fetch_prefix(session, segment["url"], MAX_MEDIA_BYTES, deadline)
                    except Exception:
                        # One expired segment must not discard other evidence.
                        continue
                    if prefix is None:
                        continue
                    media = probe_media_prefix(prefix, self.ffprobe_bin,
                                               timeout=min(2.0, max(0.05, deadline - time.monotonic())))
                    if media:
                        # The reference carries its URL only until worker returns.
                        references.append({k: v for k, v in segment.items() if k != "url"} | {"media": media})
                with self._lock:
                    self._references = references
                    self._state.update(status="source_sampled" if references else "unavailable",
                                       reference_segments=len(references),
                                       reason=None if references else "source_media_not_supported_or_budget_exhausted")
                if references:
                    self._match_recorded(deadline)
        except Exception:
            # Requests/FFprobe exceptions may contain signed URLs. Persist a
            # stable reason only; unavailable timing must never stop recording.
            self._set_state(status="unavailable", reason="source_sampling_failed")

    def _match_recorded(self, deadline=None):
        if not self._match_lock.acquire(blocking=False):
            return
        try:
            self._match_recorded_once(deadline)
        finally:
            self._match_lock.release()

    def _match_recorded_once(self, deadline=None):
        with self._lock:
            if self._state.get("video_start_utc") is not None:
                return
            references = list(self._references)
        if not references:
            return
        for path in (self.output_path, self.output_path + ".part"):
            remaining = 2.0 if deadline is None else min(2.0, deadline - time.monotonic())
            if remaining <= 0:
                return
            try:
                with open(path, "rb") as stream:
                    prefix = stream.read(MAX_MEDIA_BYTES)
            except OSError:
                continue
            recorded = probe_media_prefix(prefix, self.ffprobe_bin, timeout=remaining)
            if not recorded:
                continue
            anchor = derive_source_anchor(recorded, references)
            if anchor:
                self._set_state(status="matched", reason=None, **anchor)
                return
        self._set_state(status="unavailable", reason="recorded_media_not_uniquely_matched")

    def snapshot(self):
        with self._lock:
            return copy.deepcopy(self._state)

    def finish(self, timeout=0.5):
        deadline = time.monotonic() + max(0.0, min(timeout, self.budget_seconds))
        with self._lock:
            thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
        self._match_recorded(deadline)
        return self.snapshot()
