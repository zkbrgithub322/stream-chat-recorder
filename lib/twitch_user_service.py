from lib.i18n import tr
import io
import json
import os
import ssl
import sys
import threading
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from PIL import Image, ImageDraw, ImageFont, ImageOps

from lib.app_paths import data_dir

GQL_URL = "https://gql.twitch.tv/gql"
CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"
_MAX_AVATAR_BYTES = 5 * 1024 * 1024
_MAX_AVATAR_REDIRECTS = 3
_history_lock = threading.RLock()


def _twitch_https_context() -> ssl.SSLContext | None:
    if sys.platform != "win32":
        return None

    import truststore

    # Let Windows build and verify the chain on demand on a fresh installation.
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.set_alpn_protocols(["http/1.1"])
    return context


def get_app_dir() -> str:
    return str(data_dir())


def get_config_dir() -> str:
    cfg = os.path.join(get_app_dir(), "config")
    os.makedirs(cfg, exist_ok=True)
    return cfg


def get_cache_dir() -> str:
    c = os.path.join(get_app_dir(), "cache", "avatars")
    os.makedirs(c, exist_ok=True)
    return c


def get_history_file() -> str:
    return os.path.join(get_config_dir(), "streamers_history.json")


def ensure_dirs():
    os.makedirs(get_cache_dir(), exist_ok=True)
    os.makedirs(get_config_dir(), exist_ok=True)


def _read_streamer_history(hist_file: str, *, for_update: bool = False) -> list[dict] | None:
    try:
        with open(hist_file, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        if os.path.lexists(hist_file):
            raise OSError(tr("Не удалось прочитать файл списка стримеров."))
        return None
    except (OSError, ValueError, RecursionError) as error:
        raise OSError(tr("Не удалось прочитать файл списка стримеров.")) from error

    if not isinstance(data, list):
        raise OSError(tr("Неверный формат файла списка стримеров."))

    # Keep valid cards visible in old or hand-edited histories. A write based
    # on this filtered list would silently drop the skipped entries.
    streamers = [entry for entry in data if isinstance(entry, dict)
                 and isinstance(entry.get("login"), str) and entry["login"].strip()]
    if for_update and len(streamers) != len(data):
        raise OSError(tr("В файле списка стримеров есть некорректные записи."))
    return streamers


def load_streamer_history() -> list[dict]:
    """Read saved channels and start with an empty list on a new profile."""
    with _history_lock:
        try:
            return _read_streamer_history(get_history_file()) or []
        except OSError:
            return []


def _history_for_update() -> tuple[str, list[dict]]:
    hist_file = get_history_file()
    return hist_file, _read_streamer_history(hist_file, for_update=True) or []


def _write_streamer_history(hist_file: str, streamers: list[dict]):
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                         dir=os.path.dirname(hist_file),
                                         prefix=".streamers_history_", suffix=".tmp",
                                         delete=False) as f:
            temporary_path = f.name
            json.dump(streamers, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary_path, hist_file)
    except (UnicodeError, RecursionError) as error:
        raise OSError(tr("Не удалось сохранить файл списка стримеров.")) from error
    finally:
        if temporary_path and os.path.exists(temporary_path):
            try:
                os.remove(temporary_path)
            except OSError:
                pass


def add_or_bump_streamer(login_or_url: str, *, mark_recorded: bool = False) -> dict | None:
    login = login_or_url.strip().lower().rstrip("/")
    if "twitch.tv/" in login:
        login = login.split("twitch.tv/")[-1].split("?")[0].split("/")[0]
    login = login.lstrip("@#").strip()
    if not login or not all(c.isascii() and (c.isalnum() or c == "_") for c in login):
        return None

    with _history_lock:
        hist_file, streamers = _history_for_update()
        existing = next((entry for entry in streamers if entry["login"].lower() == login), None)
        if existing is None:
            existing = {"login": login, "display_name": login, "last_recorded": ""}
        else:
            streamers.remove(existing)
        if mark_recorded:
            existing["last_recorded"] = time.strftime("%Y-%m-%d %H:%M:%S")
        streamers.insert(0, existing)
        _write_streamer_history(hist_file, streamers)
        return existing


def remove_streamer(login: str):
    clean = login.strip().lower()
    with _history_lock:
        hist_file, streamers = _history_for_update()
        streamers = [entry for entry in streamers if entry["login"].lower() != clean]
        _write_streamer_history(hist_file, streamers)


def set_streamer_download_dir(login: str, custom_dir: str):
    clean = login.strip().lower()
    with _history_lock:
        hist_file, streamers = _history_for_update()
        for entry in streamers:
            if entry["login"].lower() == clean:
                if custom_dir and custom_dir.strip():
                    entry["download_dir"] = os.path.normpath(custom_dir.strip())
                else:
                    entry.pop("download_dir", None)
                break
        _write_streamer_history(hist_file, streamers)


def set_streamer_pinned(login: str, pinned: bool) -> bool:
    clean = login.strip().lower()
    with _history_lock:
        hist_file, streamers = _history_for_update()
        found = False
        for entry in streamers:
            if entry["login"].lower() == clean:
                found = True
                if pinned:
                    entry["pinned"] = True
                else:
                    entry.pop("pinned", None)
                break
        if found:
            _write_streamer_history(hist_file, streamers)
        return found


def is_streamer_pinned(login: str) -> bool:
    clean = login.strip().lower()
    for s in load_streamer_history():
        if s["login"].lower() == clean:
            return bool(s.get("pinned"))
    return False


def set_streamer_auto_record(login: str, enabled: bool) -> bool:
    clean = login.strip().lower()
    with _history_lock:
        hist_file, streamers = _history_for_update()
        found = False
        for entry in streamers:
            if entry["login"].lower() == clean:
                found = True
                if enabled:
                    entry["auto_record"] = True
                else:
                    entry.pop("auto_record", None)
                break
        if found:
            _write_streamer_history(hist_file, streamers)
        return found


def is_streamer_auto_record(login: str) -> bool:
    clean = login.strip().lower()
    for s in load_streamer_history():
        if s["login"].lower() == clean:
            return bool(s.get("auto_record"))
    return False


def get_streamer_download_dir(login: str) -> str:
    streamers = load_streamer_history()
    clean = login.strip().lower()
    for s in streamers:
        if s["login"].lower() == clean:
            custom = s.get("download_dir")
            if custom and os.path.isdir(custom):
                return os.path.normpath(custom)
            break
    return ""


def fetch_twitch_streamers_info(logins: list[str]) -> dict[str, dict]:
    """Fetches user and live stream data for a list of logins in ONE GQL request."""
    if not logins:
        return {}

    clean_logins = [lg.strip().lower().lstrip("@#") for lg in logins if lg.strip()]
    query = """
    query GetUsers($logins: [String!]) {
      users(logins: $logins) {
        id
        login
        displayName
        profileImageURL(width: 150)
        stream {
          id
          title
          viewersCount
          game {
            displayName
          }
        }
      }
    }
    """
    payload = json.dumps({"query": query, "variables": {"logins": clean_logins}}).encode("utf-8")
    req = urllib.request.Request(
        GQL_URL,
        data=payload,
        headers={"Client-Id": CLIENT_ID, "Content-Type": "application/json", "User-Agent": "Mozilla/5.0"}
    )
    results = {}
    with urllib.request.urlopen(req, timeout=8, context=_twitch_https_context()) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        for u in (data.get("data") or {}).get("users", []) or []:
            if not u or not u.get("login") or "stream" not in u:
                continue
            lg = u["login"].lower()
            st = u["stream"]
            # A partial response can report a failed field as null.
            if st is None and data.get("errors"):
                continue
            results[lg] = {
                "id": u.get("id"),
                "login": lg,
                "display_name": u.get("displayName") or lg,
                "avatar_url": u.get("profileImageURL"),
                "is_live": st is not None,
                "stream_id": st.get("id") if st else None,
                "title": st.get("title", "") if st else "",
                "viewers": st.get("viewersCount", 0) if st else 0,
                "game": st.get("game", {}).get("displayName", "") if (st and st.get("game")) else "",
            }

    return results


def get_cached_avatar_path(login: str) -> str:
    ensure_dirs()
    return os.path.join(get_cache_dir(), f"{login.lower()}.png")


def create_circular_avatar(pil_img: Image.Image, size: tuple[int, int] = (54, 54), border_color: tuple = None) -> Image.Image:
    """Creates a high-quality circular avatar with optional live ring."""
    # Scale 2x for supersampled anti-aliasing
    s2 = (size[0] * 2, size[1] * 2)
    img_fitted = ImageOps.fit(pil_img.convert("RGBA"), s2, centering=(0.5, 0.5))

    mask = Image.new("L", s2, 0)
    draw = ImageDraw.Draw(mask)
    draw.ellipse((0, 0, s2[0], s2[1]), fill=255)

    img_fitted.putalpha(mask)

    if border_color:
        border_canvas = Image.new("RGBA", s2, (0, 0, 0, 0))
        b_draw = ImageDraw.Draw(border_canvas)
        b_draw.ellipse((0, 0, s2[0] - 1, s2[1] - 1), outline=border_color, width=4)
        img_fitted = Image.alpha_composite(img_fitted, border_canvas)

    return img_fitted.resize(size, Image.Resampling.LANCZOS)


def create_placeholder_avatar(name: str, size: tuple[int, int] = (54, 54), is_live: bool = False) -> Image.Image:
    """Generates a stylish initials-based avatar when no image is available."""
    colors = [
        (145, 70, 255),   # Twitch Purple
        (0, 168, 204),    # Cyan
        (255, 107, 107),  # Coral
        (78, 204, 163),   # Mint
        (243, 156, 18),   # Orange
        (155, 89, 182),   # Violet
    ]
    char = (name.strip()[:1] or "?").upper()
    color_idx = sum(ord(c) for c in name.lower()) % len(colors)
    bg_color = colors[color_idx]

    s2 = (size[0] * 2, size[1] * 2)
    img = Image.new("RGBA", s2, (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((0, 0, s2[0] - 1, s2[1] - 1), fill=(*bg_color, 255))

    try:
        font = ImageFont.truetype("arial.ttf", s2[0] // 2)
    except Exception:
        font = ImageFont.load_default()

    bbox = draw.textbbox((0, 0), char, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    tx = (s2[0] - tw) / 2 - bbox[0]
    ty = (s2[1] - th) / 2 - bbox[1]
    draw.text((tx, ty), char, fill=(255, 255, 255, 255), font=font)

    if is_live:
        draw.ellipse((0, 0, s2[0] - 1, s2[1] - 1), outline=(255, 0, 85, 255), width=5)

    return img.resize(size, Image.Resampling.LANCZOS)


def _is_https_url(url: str) -> bool:
    if not isinstance(url, str) or not url:
        return False
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url):
        return False
    parsed = urllib.parse.urlsplit(url)
    return parsed.scheme.lower() == "https" and bool(parsed.hostname)


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    def http_error_302(self, req, fp, code, msg, headers):
        # CPython's default handler drains the redirect body before following it.
        fp.close()
        return super().http_error_302(req, fp, code, msg, headers)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        if not _is_https_url(resolved):
            raise urllib.error.URLError("Unsafe avatar redirect target")
        redirects = getattr(req, "_avatar_redirect_count", 0) + 1
        if redirects > _MAX_AVATAR_REDIRECTS:
            raise urllib.error.URLError("Too many avatar redirects")
        new_req = super().redirect_request(req, fp, code, msg, headers, resolved)
        if new_req is not None:
            new_req._avatar_redirect_count = redirects
        return new_req


def _download_avatar_bytes(avatar_url: str, *, timeout: float = 5.0) -> bytes:
    if not _is_https_url(avatar_url):
        raise ValueError("Only https:// avatar URLs are allowed")
    opener = urllib.request.build_opener(
        _HttpsOnlyRedirectHandler(),
        urllib.request.HTTPSHandler(context=_twitch_https_context()),
    )
    req = urllib.request.Request(avatar_url, headers={"User-Agent": "Mozilla/5.0"})
    with opener.open(req, timeout=timeout) as resp:
        if not _is_https_url(resp.geturl()):
            raise ValueError("Unsafe final avatar URL")
        content_length = resp.headers.get("Content-Length") if getattr(resp, "headers", None) else None
        if content_length is not None:
            declared = int(content_length)
            if declared < 0 or declared > _MAX_AVATAR_BYTES:
                raise ValueError("Avatar exceeds size limit")
        buf = bytearray()
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > _MAX_AVATAR_BYTES:
                raise ValueError("Avatar exceeds size limit")
        return bytes(buf)


def _save_avatar_atomic(image: Image.Image, cache_path: str) -> None:
    cache_dir = os.path.dirname(cache_path)
    os.makedirs(cache_dir, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=cache_dir, prefix=".avatar_", suffix=".tmp", delete=False
        ) as tmp:
            tmp_path = tmp.name
            image.save(tmp, format="PNG")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, cache_path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def load_avatar_image(login: str, avatar_url: str = None, is_live: bool = False, size: tuple[int, int] = (54, 54)) -> Image.Image:
    """Loads avatar from cache or downloads from URL, with live ring if live."""
    cache_path = get_cached_avatar_path(login)
    border_color = (239, 35, 60, 255) if is_live else (63, 63, 70, 255)

    if os.path.isfile(cache_path):
        try:
            with Image.open(cache_path) as cached_raw:
                return create_circular_avatar(cached_raw, size=size, border_color=border_color)
        except Exception:
            pass

    if avatar_url:
        try:
            raw_bytes = _download_avatar_bytes(avatar_url, timeout=5.0)
            with Image.open(io.BytesIO(raw_bytes)) as raw_img:
                _save_avatar_atomic(raw_img, cache_path)
                return create_circular_avatar(raw_img, size=size, border_color=border_color)
        except Exception:
            pass

    return create_placeholder_avatar(login, size=size, is_live=is_live)
