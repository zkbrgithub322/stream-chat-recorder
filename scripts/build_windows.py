"""Build, verify, and archive a local Windows x64 release candidate."""

import argparse
from hashlib import file_digest
from importlib import metadata
import os
from pathlib import Path
import platform
import runpy
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "StreamChatRecorder"
TWITCHDOWNLOADER_SHA256 = "8b1b0695f2b1b6bf0d2535fab4b84032951cded8cf4078dfdf4d58e391c813a0"
TWITCHDOWNLOADER_FILES = ("TwitchDownloaderCLI.exe", "COPYRIGHT.txt", "THIRD-PARTY-LICENSES.txt")
PACKAGE_DOCS = ("LICENSE", "README.md", "README.ru.md", "THIRD_PARTY_NOTICES.md")


def sha256(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def add_twitchdownloader(archive, bundle):
    if sha256(archive) != TWITCHDOWNLOADER_SHA256:
        raise ValueError("TwitchDownloader archive does not match the official pinned release")
    tools = bundle / "tools"
    tools.mkdir()
    with ZipFile(archive) as source:
        for name in TWITCHDOWNLOADER_FILES:
            with source.open(name) as member, (tools / name).open("xb") as output:
                shutil.copyfileobj(member, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--twitchdownloader-archive", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "win32" or platform.machine().lower() not in {"amd64", "x86_64"}:
        parser.error("A Windows x64 Python installation is required")
    archive = args.twitchdownloader_archive.resolve(strict=True)
    if sha256(archive) != TWITCHDOWNLOADER_SHA256:
        parser.error("TwitchDownloader archive does not match the official pinned release")
    for name in PACKAGE_DOCS:
        if not (ROOT / name).is_file():
            parser.error(f"Missing package document: {name}")

    version = runpy.run_path(str(ROOT / "lib" / "app_version.py"))["DISPLAY_VERSION"]
    dist = (ROOT / "dist").resolve()
    build = (ROOT / "build").resolve()
    if not dist.is_relative_to(ROOT) or not build.is_relative_to(ROOT):
        parser.error("The build and distribution directories must stay inside the checkout")
    release_dir = dist / f"release-{version}"
    archive_name = f"{APP_NAME}-{version}-win-x64.zip"
    if release_dir.exists() or (dist / archive_name).exists() or (dist / f"{archive_name}.sha256").exists():
        parser.error("This release directory or archive already exists")

    build.mkdir(exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix=f"release-{version}-", dir=build))
    windows = Path(os.environ["SystemRoot"])
    python = Path(sys.executable).resolve().parent
    environment = dict(os.environ)
    environment["PATH"] = os.pathsep.join(map(str, (
        python, python / "DLLs", python / "Scripts",
        windows / "System32", windows, windows / "System32" / "Wbem",
    )))
    environment["PYTHONUTF8"] = "1"
    environment["PYINSTALLER_CONFIG_DIR"] = str(work_dir / "pyinstaller-cache")
    qt = metadata.distribution("PySide6-Essentials").locate_file("PySide6")
    catalog = work_dir / "qml_en.qm"
    subprocess.run(
        [str(qt / "lrelease.exe"), str(ROOT / "translations" / "qml_en.ts"), "-qm", str(catalog)],
        cwd=ROOT, env=environment, check=True,
    )
    environment["SCR_BUILD_QML_CATALOG"] = str(catalog)
    package_dir = work_dir / "package"
    build_log = work_dir / "pyinstaller.log"
    print(f"Building {APP_NAME} {version}. Log: {build_log}", flush=True)
    with build_log.open("w", encoding="utf-8") as log:
        subprocess.run(
            [sys.executable, "-m", "PyInstaller", "--clean", "--noconfirm",
             "--distpath", str(package_dir), "--workpath", str(work_dir / "pyinstaller"),
             str(ROOT / f"{APP_NAME}.spec")],
            cwd=ROOT, env=environment, stdout=log, stderr=subprocess.STDOUT, check=True,
        )

    bundle = package_dir / APP_NAME
    add_twitchdownloader(archive, bundle)
    for name in PACKAGE_DOCS:
        shutil.copyfile(ROOT / name, bundle / name)
    subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "verify_windows.py"), str(bundle)],
        cwd=ROOT, env=environment, check=True,
    )

    dist.mkdir(exist_ok=True)
    if not bundle.resolve(strict=True).is_relative_to(build) or not release_dir.resolve().is_relative_to(dist):
        raise RuntimeError("Unexpected package location")
    package_zip = work_dir / archive_name
    with ZipFile(package_zip, mode="x", compression=ZIP_DEFLATED, compresslevel=6) as output:
        for file in sorted(bundle.rglob("*")):
            if file.is_file():
                output.write(file, Path(APP_NAME) / file.relative_to(bundle))
    with ZipFile(package_zip) as output:
        if output.testzip() is not None:
            raise ValueError("The release ZIP did not pass its CRC check")
    output_zip = dist / archive_name
    output_hash = dist / f"{archive_name}.sha256"
    digest = sha256(package_zip)
    release_dir.mkdir()
    bundle.rename(release_dir / APP_NAME)
    package_zip.rename(output_zip)
    with output_hash.open("x", encoding="ascii") as stream:
        stream.write(f"{digest}  {archive_name}\n")
    print(f"Verified package: {output_zip}")
    print(f"SHA-256: {digest}")


if __name__ == "__main__":
    main()
