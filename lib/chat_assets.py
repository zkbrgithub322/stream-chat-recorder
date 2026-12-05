"""Fetch and embed Twitch/BTTV/FFZ/7TV chat assets using Python's OpenSSL TLS stack.

Twitch's Fastly/Varnish edge intermittently returns empty GQL responses (`{"data": {}}`)
to .NET HttpClient's default Windows SChannel handshake, causing TwitchDownloaderCLI to
crash while loading badges or cheermotes. Populating `embeddedData` in Python allows
TwitchDownloaderCLI to complete rendering reliably in `--offline` mode.
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import base64
import hashlib
import json
import logging
import os
import re
import tempfile
import time
import urllib.error
import urllib.request

if __package__:
    from . import connection_policy
else:
    import connection_policy

logger = logging.getLogger("stream_chat_recorder.chat_assets")

TWITCH_GQL_URL = "https://gql.twitch.tv/gql"
TWITCH_WEB_CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"
DEFAULT_HTTP_TIMEOUT = 15
METADATA_TTL_SECONDS = 6 * 3600
METADATA_STALE_SECONDS = 48 * 3600
MAX_DOWNLOAD_WORKERS = 6

_BTTV_ZERO_WIDTH = frozenset({
    "SoSnowy", "IceCold", "SantaHat", "TopHat",
    "ReinDeer", "CandyCane", "cvMask", "cvHazmat",
})
_STV_FLAG_PRIVATE = 1 << 0
_STV_FLAG_ZERO_WIDTH = 1 << 8
_STV_FLAG_TWITCH_DISALLOWED = 1 << 24


def _is_valid_image_bytes(data: bytes) -> bool:
    """Verify binary payload begins with a Skia-decodable PNG/GIF/WebP/JPEG header."""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 12:
        return False
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return True
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return True
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True
    if data[:3] == b"\xff\xd8\xff":
        return True
    return False


def _default_cache_dir() -> str:
    return os.path.join(tempfile.gettempdir(), "TwitchDownloader", "py_assets")


def _safe_cache_key(raw_key: str, ext: str = "bin") -> str:
    digest = hashlib.sha256(str(raw_key).encode("utf-8", errors="ignore")).hexdigest()[:24]
    clean_ext = re.sub(r"[^a-zA-Z0-9._-]", "", ext.lstrip(".")) or "bin"
    return f"{digest}.{clean_ext}"


def _atomic_write_bytes(path: str, data: bytes, *, raise_on_error: bool = False) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    temporary = None
    try:
        os.makedirs(directory, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="wb", dir=directory, prefix=".tmp_", delete=False) as handle:
            temporary = handle.name
            handle.write(data)
            handle.flush()
        os.replace(temporary, path)
        temporary = None
    except OSError:
        if raise_on_error:
            raise
    finally:
        if temporary and os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass


def _read_cached_json(path: str, max_age_seconds: float):
    try:
        stat = os.stat(path)
    except OSError:
        return None
    if max_age_seconds is not None and (time.time() - stat.st_mtime) > max_age_seconds:
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _write_cached_json(path: str, payload) -> None:
    try:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError):
        return
    _atomic_write_bytes(path, encoded)


def _proxy_url_from_arg(proxy):
    if proxy == "":
        return ""
    if not proxy:
        return None
    if isinstance(proxy, (tuple, list)):
        return f"http://{proxy[0]}:{proxy[1]}"
    return str(proxy)


def _open_request(req, timeout=DEFAULT_HTTP_TIMEOUT, proxy=None):
    """Open an HTTP request with proxy support and automatic direct fallback on transport errors."""
    proxy_val = _proxy_url_from_arg(proxy)
    if proxy_val == "":
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(req, timeout=timeout)
    if proxy_val:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({
            "http": proxy_val,
            "https": proxy_val,
        }))
        try:
            return opener.open(req, timeout=timeout)
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            logger.debug(
                "Proxy request failed via %s, retrying direct: %s",
                connection_policy.redact_proxy_credentials(proxy_val),
                connection_policy.redact_proxy_credentials(str(exc)),
            )
            direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            return direct_opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _fetch_bytes(url: str, *, headers=None, data=None, proxy=None, timeout=DEFAULT_HTTP_TIMEOUT):
    req_headers = {"User-Agent": "Mozilla/5.0"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers)
    with _open_request(req, timeout=timeout, proxy=proxy) as resp:
        return resp.read()


def _fetch_json(url: str, *, cache_path: str | None = None, proxy=None, timeout=DEFAULT_HTTP_TIMEOUT):
    if cache_path:
        cached = _read_cached_json(cache_path, METADATA_TTL_SECONDS)
        if cached is not None:
            return cached
    try:
        raw = _fetch_bytes(url, proxy=proxy, timeout=timeout)
        parsed = json.loads(raw.decode("utf-8"))
        if cache_path:
            _write_cached_json(cache_path, parsed)
        return parsed
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        if cache_path:
            stale = _read_cached_json(cache_path, METADATA_STALE_SECONDS)
            if stale is not None:
                return stale
        raise
    except Exception:
        if cache_path:
            stale = _read_cached_json(cache_path, METADATA_STALE_SECONDS)
            if stale is not None:
                return stale
        raise


def _fetch_gql(query: str, *, proxy=None, timeout=DEFAULT_HTTP_TIMEOUT):
    payload = json.dumps({"query": query, "variables": {}}).encode("utf-8")
    raw = _fetch_bytes(
        TWITCH_GQL_URL,
        headers={
            "Client-ID": TWITCH_WEB_CLIENT_ID,
            "Content-Type": "application/json",
        },
        data=payload,
        proxy=proxy,
        timeout=timeout,
    )
    return json.loads(raw.decode("utf-8"))


def _download_image_cached(url: str, cache_folder: str, key: str, *, proxy=None) -> bytes | None:
    if not url:
        return None
    cache_path = os.path.join(cache_folder, _safe_cache_key(key, "img"))
    try:
        if os.path.isfile(cache_path):
            with open(cache_path, "rb") as handle:
                cached = handle.read()
            if _is_valid_image_bytes(cached):
                return cached
            try:
                os.remove(cache_path)
            except OSError:
                pass
    except OSError:
        pass

    try:
        raw = _fetch_bytes(url, proxy=proxy, timeout=DEFAULT_HTTP_TIMEOUT)
    except Exception:
        return None
    if not _is_valid_image_bytes(raw):
        return None
    _atomic_write_bytes(cache_path, raw)
    return raw


def _collect_twitch_badges(comments, streamer_id: int, cache_dir: str, existing_badges, *, proxy=None) -> list:
    needed_by_set = {}
    for comment in comments:
        msg = comment.get("message") or {}
        for badge in msg.get("user_badges") or ():
            set_id = (badge.get("_id") or "").strip()
            version = str(badge.get("version") if badge.get("version") is not None else "").strip()
            if set_id and version:
                needed_by_set.setdefault(set_id, set()).add(version)

    if not needed_by_set:
        return []

    existing_names = {
        entry.get("name")
        for entry in (existing_badges or ())
        if isinstance(entry, dict) and entry.get("name")
    }
    needed_sets = {k: v for k, v in needed_by_set.items() if k not in existing_names}
    if not needed_sets:
        return []

    meta_dir = os.path.join(cache_dir, "meta")
    badge_lookup = {}

    def _merge_badge_list(items):
        if not isinstance(items, list):
            return
        for item in items:
            if not isinstance(item, dict):
                continue
            sid = item.get("setID") or item.get("name")
            ver = str(item.get("version") if item.get("version") is not None else "")
            url = item.get("imageURL") or item.get("image_url_2x")
            if sid and ver and url:
                badge_lookup[(sid, ver)] = {
                    "title": item.get("title") or sid,
                    "description": item.get("description") or "",
                    "url": url,
                }

    # Global badges
    global_cache = os.path.join(meta_dir, "twitch_global_badges.json")
    global_data = _read_cached_json(global_cache, METADATA_TTL_SECONDS)
    if global_data is None:
        try:
            resp = _fetch_gql(
                "query{badges{imageURL(size:DOUBLE),description,title,setID,version}}",
                proxy=proxy,
            )
            badges_list = ((resp or {}).get("data") or {}).get("badges")
            if isinstance(badges_list, list) and badges_list:
                global_data = badges_list
                _write_cached_json(global_cache, global_data)
        except Exception as exc:
            logger.debug("Global badge GQL lookup failed: %s", exc)
    if global_data is None:
        global_data = _read_cached_json(global_cache, METADATA_STALE_SECONDS)
    _merge_badge_list(global_data)

    # Channel broadcast badges (override global for matching setID+version)
    if streamer_id and int(streamer_id) > 0:
        chan_cache = os.path.join(meta_dir, f"twitch_chan_badges_{int(streamer_id)}.json")
        chan_data = _read_cached_json(chan_cache, METADATA_TTL_SECONDS)
        if chan_data is None:
            try:
                resp = _fetch_gql(
                    f"query{{user(id: {int(streamer_id)}){{broadcastBadges{{imageURL(size:DOUBLE),description,title,setID,version}}}}}}",
                    proxy=proxy,
                )
                user_obj = ((resp or {}).get("data") or {}).get("user")
                if isinstance(user_obj, dict) and isinstance(user_obj.get("broadcastBadges"), list):
                    chan_data = user_obj["broadcastBadges"]
                    _write_cached_json(chan_cache, chan_data)
            except Exception as exc:
                logger.debug("Channel badge GQL lookup failed: %s", exc)
        if chan_data is None:
            chan_data = _read_cached_json(chan_cache, METADATA_STALE_SECONDS)
        _merge_badge_list(chan_data)

    badge_cache_dir = os.path.join(cache_dir, "badges")
    tasks = []
    for sid, versions in needed_sets.items():
        for ver in versions:
            meta = badge_lookup.get((sid, ver))
            if meta and meta.get("url"):
                tasks.append((sid, ver, meta))

    if not tasks:
        return []

    downloaded = {}
    with ThreadPoolExecutor(max_workers=MAX_DOWNLOAD_WORKERS) as pool:
        future_map = {
            pool.submit(
                _download_image_cached,
                meta["url"],
                badge_cache_dir,
                f"{sid}_{ver}_{meta['url']}",
                proxy=proxy,
            ): (sid, ver, meta)
            for sid, ver, meta in tasks
        }
        for future in as_completed(future_map):
            sid, ver, meta = future_map[future]
            try:
                raw = future.result()
            except Exception:
                raw = None
            if raw:
                downloaded.setdefault(sid, {})[ver] = {
                    "title": meta["title"],
                    "description": meta["description"],
                    "bytes": base64.b64encode(raw).decode("ascii"),
                }

    return [
        {"name": sid, "versions": versions_map}
        for sid, versions_map in downloaded.items()
        if versions_map
    ]


def _collect_first_party_emotes(comments, cache_dir: str, existing_first_party, *, proxy=None) -> list:
    existing_ids = {
        entry.get("id")
        for entry in (existing_first_party or ())
        if isinstance(entry, dict) and entry.get("id")
    }
    wanted_ids = set()
    for comment in comments:
        msg = comment.get("message") or {}
        for frag in msg.get("fragments") or ():
            emoticon = frag.get("emoticon") if isinstance(frag, dict) else None
            eid = emoticon.get("emoticon_id") if isinstance(emoticon, dict) else None
            if eid and eid not in existing_ids:
                wanted_ids.add(str(eid))
        for em in msg.get("emoticons") or ():
            eid = em.get("_id") if isinstance(em, dict) else None
            if eid and eid not in existing_ids:
                wanted_ids.add(str(eid))

    if not wanted_ids:
        return []

    emote_cache_dir = os.path.join(cache_dir, "emotes")

    def _fetch_one(eid: str):
        for scale in (2, 1):
            url = f"https://static-cdn.jtvnw.net/emoticons/v2/{eid}/default/dark/{scale}.0"
            raw = _download_image_cached(url, emote_cache_dir, f"1p_{eid}_{scale}", proxy=proxy)
            if raw:
                return {
                    "id": eid,
                    "imageScale": scale,
                    "data": base64.b64encode(raw).decode("ascii"),
                    "name": eid,
                    "width": 0,
                    "height": 0,
                }
        return None

    results = []
    with ThreadPoolExecutor(max_workers=MAX_DOWNLOAD_WORKERS) as pool:
        for item in pool.map(_fetch_one, sorted(wanted_ids)):
            if item is not None:
                results.append(item)
    return results


def _collect_message_tokens(comments):
    tokens = set()
    bodies = []
    for comment in comments:
        msg = comment.get("message") or {}
        body = msg.get("body") or ""
        if body:
            bodies.append(body)
            tokens.update(body.split())
    return tokens, bodies


def _emote_present_in_chat(code: str, tokens: set, bodies: list) -> bool:
    if not code:
        return False
    if not any(ch.isspace() for ch in code):
        return code in tokens
    pattern = re.compile(rf"(?:^|\s){re.escape(code)}(?=$|\s)")
    return any(pattern.search(body) for body in bodies)


def _fetch_bttv_candidates(streamer_id: int, meta_dir: str, *, proxy=None) -> list:
    candidates = []
    try:
        global_list = _fetch_json(
            "https://api.betterttv.net/3/cached/emotes/global",
            cache_path=os.path.join(meta_dir, "bttv_global.json"),
            proxy=proxy,
        )
        if isinstance(global_list, list):
            candidates.extend(global_list)
    except Exception as exc:
        logger.debug("BTTV global metadata fetch failed: %s", exc)

    if streamer_id and int(streamer_id) > 0:
        try:
            chan_obj = _fetch_json(
                f"https://api.betterttv.net/3/cached/users/twitch/{int(streamer_id)}",
                cache_path=os.path.join(meta_dir, f"bttv_chan_{int(streamer_id)}.json"),
                proxy=proxy,
            )
            if isinstance(chan_obj, dict):
                candidates.extend(chan_obj.get("channelEmotes") or ())
                candidates.extend(chan_obj.get("sharedEmotes") or ())
        except Exception as exc:
            logger.debug("BTTV channel metadata fetch failed: %s", exc)

    items = []
    for em in candidates:
        if not isinstance(em, dict):
            continue
        eid = em.get("id")
        code = em.get("code")
        if eid and code:
            items.append({
                "provider": "bttv",
                "id": str(eid),
                "code": str(code),
                "urls": [
                    (2, f"https://cdn.betterttv.net/emote/{eid}/2x"),
                    (1, f"https://cdn.betterttv.net/emote/{eid}/1x"),
                ],
                "is_zw": str(code) in _BTTV_ZERO_WIDTH,
            })
    return items


def _fetch_ffz_candidates(streamer_id: int, meta_dir: str, *, proxy=None) -> list:
    candidates = []
    try:
        global_list = _fetch_json(
            "https://api.betterttv.net/3/cached/frankerfacez/emotes/global",
            cache_path=os.path.join(meta_dir, "ffz_global.json"),
            proxy=proxy,
        )
        if isinstance(global_list, list):
            candidates.extend(global_list)
    except Exception as exc:
        logger.debug("FFZ global metadata fetch failed: %s", exc)

    if streamer_id and int(streamer_id) > 0:
        try:
            chan_list = _fetch_json(
                f"https://api.betterttv.net/3/cached/frankerfacez/users/twitch/{int(streamer_id)}",
                cache_path=os.path.join(meta_dir, f"ffz_chan_{int(streamer_id)}.json"),
                proxy=proxy,
            )
            if isinstance(chan_list, list):
                candidates.extend(chan_list)
        except Exception as exc:
            logger.debug("FFZ channel metadata fetch failed: %s", exc)

    items = []
    for em in candidates:
        if not isinstance(em, dict):
            continue
        eid = em.get("id")
        code = em.get("code")
        if not (eid and code):
            continue
        animated = bool(em.get("animated"))
        urls = (
            [
                (2, f"https://cdn.betterttv.net/frankerfacez_emote/{eid}/animated/2"),
                (1, f"https://cdn.betterttv.net/frankerfacez_emote/{eid}/animated/1"),
            ]
            if animated
            else [
                (2, f"https://cdn.betterttv.net/frankerfacez_emote/{eid}/2"),
                (1, f"https://cdn.betterttv.net/frankerfacez_emote/{eid}/1"),
            ]
        )
        items.append({
            "provider": "ffz",
            "id": str(eid),
            "code": str(code),
            "urls": urls,
            "is_zw": False,
        })
    return items


def _fetch_stv_candidates(streamer_id: int, meta_dir: str, *, proxy=None) -> list:
    candidates = []
    try:
        global_obj = _fetch_json(
            "https://7tv.io/v3/emote-sets/global",
            cache_path=os.path.join(meta_dir, "stv_global.json"),
            proxy=proxy,
        )
        if isinstance(global_obj, dict):
            candidates.extend(global_obj.get("emotes") or ())
    except Exception as exc:
        logger.debug("7TV global metadata fetch failed: %s", exc)

    if streamer_id and int(streamer_id) > 0:
        try:
            chan_obj = _fetch_json(
                f"https://7tv.io/v3/users/twitch/{int(streamer_id)}",
                cache_path=os.path.join(meta_dir, f"stv_chan_{int(streamer_id)}.json"),
                proxy=proxy,
            )
            if isinstance(chan_obj, dict):
                emote_set = chan_obj.get("emote_set") or {}
                if isinstance(emote_set, dict):
                    candidates.extend(emote_set.get("emotes") or ())
        except Exception as exc:
            logger.debug("7TV channel metadata fetch failed: %s", exc)

    items = []
    for stv_emote in candidates:
        if not isinstance(stv_emote, dict):
            continue
        code = stv_emote.get("name")
        eid = stv_emote.get("id")
        data = stv_emote.get("data") or {}
        if not (code and eid and isinstance(data, dict)):
            continue
        data_flags = int(data.get("flags") or 0)
        active_flags = int(stv_emote.get("flags") or 0)
        if (data_flags & _STV_FLAG_TWITCH_DISALLOWED) or (data_flags & _STV_FLAG_PRIVATE):
            continue

        host = data.get("host") or {}
        host_url = str(host.get("url") or "").strip()
        files = host.get("files") or ()
        if not host_url or not files:
            continue
        if host_url.startswith("//"):
            base_url = f"https:{host_url}"
        elif host_url.startswith(("https://", "http://")):
            base_url = host_url
        else:
            base_url = f"https://{host_url}"

        webp_files = {}
        for file_item in files:
            if not isinstance(file_item, dict):
                continue
            fmt = str(file_item.get("format") or "").upper()
            fname = str(file_item.get("name") or "")
            if fmt == "WEBP" and fname:
                match = re.match(r"^(\d+)x\.webp$", fname, re.IGNORECASE)
                scale = int(match.group(1)) if match else 2
                webp_files[scale] = fname

        if not webp_files:
            continue

        ordered_urls = []
        for pref_scale in (2, 1, 3, 4):
            if pref_scale in webp_files:
                ordered_urls.append((pref_scale, f"{base_url}/{webp_files[pref_scale]}"))
        if not ordered_urls:
            scale, fname = next(iter(webp_files.items()))
            ordered_urls.append((scale, f"{base_url}/{fname}"))

        is_zw = bool(data_flags & _STV_FLAG_ZERO_WIDTH) or (active_flags == 1)
        items.append({
            "provider": "stv",
            "id": str(eid),
            "code": str(code),
            "urls": ordered_urls,
            "is_zw": is_zw,
        })
    return items


def _collect_third_party_emotes(comments, streamer_id: int, cache_dir: str, existing_third_party, *, proxy=None) -> list:
    tokens, bodies = _collect_message_tokens(comments)
    if not tokens:
        return []

    seen_codes = {
        entry.get("name")
        for entry in (existing_third_party or ())
        if isinstance(entry, dict) and entry.get("name")
    }
    meta_dir = os.path.join(cache_dir, "meta")
    selected = []

    for fetcher in (_fetch_bttv_candidates, _fetch_ffz_candidates, _fetch_stv_candidates):
        try:
            candidates = fetcher(streamer_id, meta_dir, proxy=proxy)
        except Exception:
            candidates = []
        for candidate in candidates:
            code = candidate["code"]
            if code in seen_codes:
                continue
            if _emote_present_in_chat(code, tokens, bodies):
                seen_codes.add(code)
                selected.append(candidate)

    if not selected:
        return []

    def _fetch_one(candidate):
        provider_dir = os.path.join(cache_dir, candidate["provider"])
        for scale, url in candidate["urls"]:
            raw = _download_image_cached(url, provider_dir, f"{candidate['provider']}_{candidate['id']}_{scale}", proxy=proxy)
            if raw:
                return {
                    "id": candidate["id"],
                    "imageScale": scale,
                    "data": base64.b64encode(raw).decode("ascii"),
                    "name": candidate["code"],
                    "width": 0,
                    "height": 0,
                    "isZeroWidth": bool(candidate["is_zw"]),
                }
        return None

    results = []
    with ThreadPoolExecutor(max_workers=MAX_DOWNLOAD_WORKERS) as pool:
        for item in pool.map(_fetch_one, selected):
            if item is not None:
                results.append(item)
    return results


def _collect_bits(comments, streamer_id: int, cache_dir: str, existing_bits, *, proxy=None) -> list:
    bit_bodies = [
        (comment.get("message") or {}).get("body") or ""
        for comment in comments
        if int((comment.get("message") or {}).get("bits_spent") or 0) > 0
    ]
    if not bit_bodies:
        return []

    existing_prefixes = {
        entry.get("prefix")
        for entry in (existing_bits or ())
        if isinstance(entry, dict) and entry.get("prefix")
    }

    try:
        cid_str = str(int(streamer_id)) if streamer_id else "0"
        resp = _fetch_gql(
            "query{cheerConfig{groups{nodes{id, prefix, tiers{bits}}, templateURL}},"
            f"user(id:\\\"{cid_str}\\\"){{cheer{{cheerGroups{{nodes{{id,prefix,tiers{{bits}}}},templateURL}}}}}}}}",
            proxy=proxy,
        )
    except Exception as exc:
        logger.debug("Cheer bits GQL lookup failed: %s", exc)
        return []

    data = (resp or {}).get("data") or {}
    groups = []
    cheer_cfg = data.get("cheerConfig") or {}
    if isinstance(cheer_cfg, dict) and isinstance(cheer_cfg.get("groups"), list):
        groups.extend(cheer_cfg["groups"])
    user_cheer = ((data.get("user") or {}).get("cheer") or {})
    if isinstance(user_cheer, dict) and isinstance(user_cheer.get("cheerGroups"), list):
        groups.extend(user_cheer["cheerGroups"])

    bits_dir = os.path.join(cache_dir, "bits")
    results = []
    seen = set(existing_prefixes)
    for group in groups:
        if not isinstance(group, dict):
            continue
        template_url = group.get("templateURL") or ""
        if not template_url:
            continue
        for node in group.get("nodes") or ():
            if not isinstance(node, dict):
                continue
            prefix = node.get("prefix") or ""
            if not prefix or prefix in seen:
                continue
            pattern = re.compile(rf"(?:^|\s){re.escape(prefix)}(?=[1-9])")
            if not any(pattern.search(body) for body in bit_bodies):
                continue
            seen.add(prefix)
            tier_list = {}
            for tier in node.get("tiers") or ():
                if not isinstance(tier, dict) or tier.get("bits") is None:
                    continue
                min_bits = int(tier["bits"])
                url = (
                    template_url
                    .replace("PREFIX", prefix.lower())
                    .replace("BACKGROUND", "dark")
                    .replace("ANIMATION", "animated")
                    .replace("TIER", str(min_bits))
                    .replace("SCALE.EXTENSION", "2.gif")
                )
                raw = _download_image_cached(url, bits_dir, f"{node.get('id', prefix)}_{min_bits}_2", proxy=proxy)
                if raw:
                    tier_name = f"{prefix}{min_bits}"
                    tier_list[str(min_bits)] = {
                        "id": tier_name,
                        "imageScale": 2,
                        "data": base64.b64encode(raw).decode("ascii"),
                        "name": tier_name,
                        "width": 0,
                        "height": 0,
                    }
            if tier_list:
                results.append({"prefix": prefix, "tierList": tier_list})
    return results


def populate_embedded_chat_assets(root: dict, *, proxy=None, cache_dir=None, log_callback=None) -> dict:
    """Populate `root['embeddedData']` with Twitch badges, 1st/3rd-party emotes, and bits."""
    comments = root.get("comments") if isinstance(root, dict) else None
    if not isinstance(comments, list):
        comments = []

    streamer = (root.get("streamer") or {}) if isinstance(root, dict) else {}
    try:
        streamer_id = int(streamer.get("id") or 0)
    except (TypeError, ValueError):
        streamer_id = 0

    embedded = root.get("embeddedData")
    if not isinstance(embedded, dict):
        embedded = {}
        root["embeddedData"] = embedded
    for key in ("thirdParty", "firstParty", "twitchBadges", "twitchBits"):
        if not isinstance(embedded.get(key), list):
            embedded[key] = []

    resolved_cache = cache_dir or _default_cache_dir()
    bridge = None
    effective_proxy = proxy
    try:
        if isinstance(proxy, str):
            bridge = connection_policy.open_recording_proxy_bridge(proxy)
            if bridge is not None:
                effective_proxy = bridge.proxy_url

        new_badges = _collect_twitch_badges(
            comments, streamer_id, resolved_cache, embedded["twitchBadges"], proxy=effective_proxy
        )
        new_first = _collect_first_party_emotes(
            comments, resolved_cache, embedded["firstParty"], proxy=effective_proxy
        )
        new_third = _collect_third_party_emotes(
            comments, streamer_id, resolved_cache, embedded["thirdParty"], proxy=effective_proxy
        )
        new_bits = _collect_bits(
            comments, streamer_id, resolved_cache, embedded["twitchBits"], proxy=effective_proxy
        )

        embedded["twitchBadges"].extend(new_badges)
        embedded["firstParty"].extend(new_first)
        embedded["thirdParty"].extend(new_third)
        embedded["twitchBits"].extend(new_bits)

        counts = {
            "badges": len(new_badges),
            "first_party": len(new_first),
            "third_party": len(new_third),
            "bits": len(new_bits),
        }
        if log_callback is not None:
            log_callback(
                f"Embedded chat assets via Python TLS: "
                f"badges={counts['badges']}, first_party={counts['first_party']}, "
                f"third_party={counts['third_party']}, bits={counts['bits']}"
            )
        return counts
    finally:
        if bridge is not None:
            try:
                bridge.close()
            except Exception:
                pass


def prepare_embedded_chat_json(
    chat_json_path: str,
    output_json_path: str,
    *,
    proxy=None,
    cache_dir=None,
    log_callback=None,
) -> dict:
    """Read chat JSON, embed assets via OpenSSL, and atomically write output_json_path."""
    with open(chat_json_path, "r", encoding="utf-8") as handle:
        root = json.load(handle)

    counts = populate_embedded_chat_assets(
        root, proxy=proxy, cache_dir=cache_dir, log_callback=log_callback
    )
    encoded = json.dumps(root, ensure_ascii=False).encode("utf-8")
    _atomic_write_bytes(os.path.abspath(output_json_path), encoded, raise_on_error=True)
    return counts
