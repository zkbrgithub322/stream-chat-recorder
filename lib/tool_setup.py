"""Download and cache pinned recording tools for the standalone Windows app."""

from collections.abc import Callable, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
import errno
from functools import lru_cache
from hashlib import file_digest, sha256
import os
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.parse import urljoin, urlsplit
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

import requests

from lib.app_paths import data_dir
from lib.i18n import tr


_CHUNK_SIZE = 256 * 1024
_DOWNLOAD_CHUNK_SIZE = 32 * 1024
_PROGRESS_INTERVAL = 0.15
_DOWNLOAD_TIMEOUT = 600
_LOCK_TIMEOUT = 660
_RELEASE_HOSTS = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}


@dataclass(frozen=True)
class ToolSetupProgress:
    """A package's waiting, downloading, installing, or ready status.

    The two active phases count bytes. Waiting is indeterminate and ready is complete.
    """
    tool: str
    phase: str
    completed: int
    total: int


class _PackageProgress:
    def __init__(self, tool: str, callback: Callable[[ToolSetupProgress], None] | None):
        self._tool = tool
        self._callback = callback
        self._previous = None
        self._updated_at = 0.0

    def __call__(self, phase: str, completed: int = 0, total: int = 0) -> None:
        if self._callback is None:
            return
        update = ToolSetupProgress(self._tool, phase, completed, total)
        if update == self._previous:
            return
        now = monotonic()
        if (self._previous is not None and self._previous.phase == phase
                and completed < total and now - self._updated_at < _PROGRESS_INTERVAL):
            return
        self._previous = update
        self._updated_at = now
        self._callback(update)


@dataclass(frozen=True)
class _File:
    path: str
    size: int
    sha256: str

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class _Package:
    label: str
    version: str
    url: str
    size: int
    sha256: str
    files: tuple[_File, ...]
    archive: bool = False

    @property
    def directory(self) -> str:
        return f"{self.label.lower()}-{self.version}-{self.sha256[:12]}"


_YT_DLP = _Package(
    "yt-dlp",
    "2026.11.23",
    "https://github.com/yt-dlp/yt-dlp/releases/download/2026.11.23/yt-dlp.exe",
    23627865,
    "622ed48023cac1daa52a3bf3a6ac38f03514de214b5f0fa069389fd0f6d17e5c",
    (_File("yt-dlp.exe", 23627865, "622ed48023cac1daa52a3bf3a6ac38f03514de214b5f0fa069389fd0f6d17e5c"),),
)
_FFMPEG = _Package(
    "FFmpeg",
    "9.1",
    "https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-essentials_build.zip",
    119467219,
    "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd",
    (
        _File(
            "ffmpeg-9.1-essentials_build/bin/ffmpeg.exe",
            110590976,
            "ed8f66cb877087a96f5bbb40a2944f0e764f2ad8870d5cb647360d912e62bc07",
        ),
        _File(
            "ffmpeg-9.1-essentials_build/bin/ffprobe.exe",
            110374912,
            "df0199f606faa88e9ad192732a7c3987acfb647663534c297772e17730611a08",
        ),
        _File(
            "ffmpeg-9.1-essentials_build/LICENSE",
            35147,
            "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903",
        ),
    ),
    archive=True,
)
_TWITCH_DOWNLOADER = _Package(
    "TwitchDownloaderCLI",
    "1.56.5",
    "https://github.com/lay295/TwitchDownloader/releases/download/1.56.5/TwitchDownloaderCLI-1.56.5-Windows-x64.zip",
    52226305,
    "8b1b0695f2b1b6bf0d2535fab4b84032951cded8cf4078dfdf4d58e391c813a0",
    (
        _File(
            "TwitchDownloaderCLI.exe", 68979921,
            "a4c855e0825bce18d7a47f7ba66bd0934557c45e8d763f4becb492186b4704de",
        ),
        _File("COPYRIGHT.txt", 2199, "0bbe7b0458bed417f70981a598fd257a5fee32fe3e70ccdf178774b9aa0dbf3e"),
        _File("THIRD-PARTY-LICENSES.txt", 156975, "826f542cf7f4ee8e06f75876a6066e2ec370b28803b764990b47b9e50cd742ad"),
    ),
    archive=True,
)
_TOOLS = {
    member.name.lower().removesuffix(".exe"): package
    for package in (_YT_DLP, _FFMPEG, _TWITCH_DOWNLOADER)
    for member in package.files
    if member.name.endswith(".exe")
}


def _check_stop(should_stop: Callable[[], bool] | None) -> None:
    if should_stop is not None and should_stop():
        raise InterruptedError(tr("Подготовка инструментов записи отменена."))


@lru_cache(maxsize=32)
def _cached_sha256(path: Path, observed_stat: tuple[int, ...]) -> str:
    # The stat fields invalidate the memo when something replaces or modifies the file.
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def _package_ready(root: Path, package: _Package) -> bool:
    directory = root / package.directory
    try:
        if directory.resolve(strict=True) != directory:
            return False
        for member in package.files:
            path = directory / member.name
            details = path.stat(follow_symlinks=False)
            if not stat.S_ISREG(details.st_mode) or details.st_size != member.size:
                return False
            fingerprint = (*details[:2], details.st_mtime_ns, details.st_ctime_ns, details.st_size)
            if _cached_sha256(path, fingerprint) != member.sha256:
                return False
    except OSError:
        return False
    return True


def cached_tool(name: str) -> str | None:
    """Return a verified tool installed in the application profile."""
    tool = name.lower().removesuffix(".exe")
    package = _TOOLS.get(tool)
    if package is None:
        return None
    root = (data_dir() / "tools").resolve()
    if _package_ready(root, package):
        executable = next(member.name for member in package.files if member.name.lower() == f"{tool}.exe")
        return str(root / package.directory / executable)
    return None


@contextmanager
def _install_lock(path: Path, should_stop: Callable[[], bool] | None,
                  on_wait: Callable[[], None] | None = None):
    import msvcrt

    deadline = monotonic() + _LOCK_TIMEOUT
    with path.open("a+b") as lock:
        while True:
            _check_stop(should_stop)
            lock.seek(0)
            try:
                # Windows permits locking a byte past EOF. A process exit releases it.
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as error:
                if error.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise
                if monotonic() >= deadline:
                    raise TimeoutError("tool setup lock") from error
                if on_wait is not None:
                    on_wait()
                    on_wait = None
                sleep(0.2)
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def _download(package: _Package, destination: Path, should_stop: Callable[[], bool] | None,
              report: _PackageProgress) -> None:
    report("downloading", 0, package.size)
    deadline = monotonic() + _DOWNLOAD_TIMEOUT
    url = package.url
    with requests.Session() as session:
        for _ in range(5):
            _check_stop(should_stop)
            parsed = urlsplit(url)
            if parsed.scheme != "https" or parsed.hostname not in _RELEASE_HOSTS:
                raise ValueError("unexpected download location")
            with session.get(
                url,
                allow_redirects=False,
                headers={"Accept-Encoding": "identity"},
                stream=True,
                timeout=(8, 6),
            ) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers["Location"])
                    continue
                response.raise_for_status()
                digest = sha256()
                received = 0
                with destination.open("xb") as output:
                    for chunk in response.iter_content(chunk_size=_DOWNLOAD_CHUNK_SIZE):
                        _check_stop(should_stop)
                        if monotonic() >= deadline:
                            raise TimeoutError("tool download")
                        received += len(chunk)
                        if received > package.size:
                            raise ValueError("unexpected download size")
                        output.write(chunk)
                        digest.update(chunk)
                        report("downloading", received, package.size)
                if received != package.size or digest.hexdigest() != package.sha256:
                    raise ValueError("tool download integrity check")
                return
    raise ValueError("too many download redirects")


def _extract_tools(package: _Package, download: Path, staging: Path, should_stop,
                   report: _PackageProgress) -> None:
    _check_stop(should_stop)
    total = sum(member.size for member in package.files)
    report("installing", 0, total)
    if not package.archive:
        download.rename(staging / package.files[0].name)
        report("installing", total, total)
        return

    extracted = 0
    with ZipFile(download) as archive:
        names = archive.namelist()
        for member in package.files:
            if names.count(member.path) != 1:
                raise ValueError("unexpected archive contents")
            info = archive.getinfo(member.path)
            if info.is_dir() or stat.S_ISLNK(info.external_attr >> 16) or info.file_size != member.size:
                raise ValueError("unexpected archive entry")
            digest = sha256()
            with archive.open(info) as source, (staging / member.name).open("xb") as output:
                while chunk := source.read(_CHUNK_SIZE):
                    _check_stop(should_stop)
                    output.write(chunk)
                    digest.update(chunk)
                    extracted += len(chunk)
                    report("installing", extracted, total)
            if digest.hexdigest() != member.sha256:
                raise ValueError("tool archive integrity check")


def _install_package(root: Path, package: _Package, notify, should_stop, progress) -> None:
    target = root / package.directory
    report = _PackageProgress(package.label, progress)
    lock = root / f".{package.directory}.lock"
    with _install_lock(lock, should_stop, on_wait=lambda: report("waiting")):
        if _package_ready(root, package):
            report("ready", 1, 1)
            return
        _check_stop(should_stop)
        if notify:
            notify(tr("Загружаем инструмент записи {tool}…").format(tool=package.label))
        with TemporaryDirectory(prefix=".tool-download-", dir=root) as folder:
            work = Path(folder)
            download = work / "asset"
            staging = work / "ready"
            staging.mkdir()
            _download(package, download, should_stop, report)
            _extract_tools(package, download, staging, should_stop, report)
            _check_stop(should_stop)
            previous = None
            if os.path.lexists(target):
                previous = root / f".{target.name}.previous-{uuid4().hex}"
                target.rename(previous)
            try:
                staging.rename(target)
            except OSError:
                if previous is not None:
                    previous.rename(target)
                raise
        report("ready", 1, 1)
        if notify:
            notify(tr("Инструмент записи {tool} готов.").format(tool=package.label))


def ensure_tools(
    names: Iterable[str],
    *,
    notify: Callable[[str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    progress: Callable[[ToolSetupProgress], None] | None = None,
) -> None:
    """Install missing managed tools, reporting progress synchronously when requested."""
    packages = dict.fromkeys(_TOOLS[name.lower().removesuffix(".exe")] for name in names)
    if not packages:
        return
    if sys.platform != "win32":
        raise OSError(tr("Автоматическая установка инструментов доступна в сборке Windows x64."))
    root = (data_dir() / "tools").resolve()
    for package in packages:
        try:
            root.mkdir(parents=True, exist_ok=True)
            _install_package(root, package, notify, should_stop, progress)
        except InterruptedError:
            raise
        except (OSError, requests.RequestException, ValueError, BadZipFile) as error:
            raise OSError(tr(
                "Не удалось подготовить инструмент {tool}. Проверьте подключение к GitHub "
                "и свободное место на диске, затем повторите попытку."
            ).format(tool=package.label)) from error
