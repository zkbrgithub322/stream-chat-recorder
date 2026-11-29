"""Wrap the verified Windows ZIP in a single self-extracting GUI launcher."""

import argparse
import os
from pathlib import Path, PurePosixPath
import platform
import re
import runpy
import shutil
import subprocess
import tempfile
from zipfile import ZipFile

import pefile

from build_windows import APP_NAME, PACKAGE_DOCS, ROOT, sha256

WRAPPER = ROOT / "packaging" / "single" / "Launcher.cs"
MANIFEST = ROOT / "packaging" / "single" / "StreamChatRecorder.manifest"
APP_TITLE = "Stream & Chat Recorder"
EXE_NAME = f"{APP_NAME}.exe"
IGNORED_PATHS = frozenset({".git", ".env", ".payload-sha256", "cache", "config", "handoffs", "logs", "sessions", "userdata"})


def validate_payload(payload, version, windows_version):
    """Preflight the ZIP produced by build_windows.py before embedding it."""
    with ZipFile(payload) as archive:
        names = set()
        for entry in archive.infolist():
            path = PurePosixPath(entry.filename)
            if (len(path.parts) < 2 or path.parts[0] != APP_NAME or entry.is_dir()
                    or entry.filename != path.as_posix() or "\\" in entry.filename
                    or any(":" in part or part in {".", ".."} or part.endswith((".", " "))
                           or part.casefold() in IGNORED_PATHS for part in path.parts)
                    or path.suffix.casefold() == ".jsonl"):
                raise ValueError(f"Unexpected runtime archive entry: {entry.filename}")
            if entry.filename.casefold() in names:
                raise ValueError(f"Duplicate runtime archive entry: {entry.filename}")
            names.add(entry.filename.casefold())
        required = {
            EXE_NAME, *PACKAGE_DOCS, "_internal/qml/Main.qml", "_internal/PySide6/Qt6Core.dll",
            "_internal/licenses/Qt/NOTICE.md", "_internal/licenses/Python/LICENSE.txt",
        }
        if not all(f"{APP_NAME}/{name}".casefold() in names for name in required):
            raise ValueError("The runtime ZIP is missing the app, Qt, or notices.")
        damaged = archive.testzip()
        if damaged:
            raise ValueError(f"Damaged runtime archive entry: {damaged}")
        with pefile.PE(data=archive.read(f"{APP_NAME}/{EXE_NAME}")) as exe:
            fixed = exe.VS_FIXEDFILEINFO[0]
            actual = (*divmod(fixed.FileVersionMS, 2**16), *divmod(fixed.FileVersionLS, 2**16))
            if exe.FILE_HEADER.Machine != 0x8664 or actual != windows_version:
                raise ValueError(f"The embedded EXE must be Windows x64 version {version}: got {actual}.")


def write_metadata(path, version, windows_version, payload_sha):
    dotted = ".".join(map(str, windows_version))
    content = f'''using System.Reflection;

[assembly: AssemblyTitle("{APP_TITLE}")]
[assembly: AssemblyProduct("{APP_TITLE}")]
[assembly: AssemblyDescription("Portable launcher for {APP_TITLE}")]
[assembly: AssemblyCopyright("Stream & Chat Recorder Contributors")]
[assembly: AssemblyVersion("{dotted}")]
[assembly: AssemblyFileVersion("{dotted}")]
[assembly: AssemblyInformationalVersion("{version}")]

internal static class BuildInfo
{{
    internal const string Version = "{version}";
    internal const string PayloadSha256 = "{payload_sha}";
}}
'''
    path.write_text(content, encoding="utf-8", newline="\n")


def write_manifest(path, windows_version):
    dotted = ".".join(map(str, windows_version))
    template = MANIFEST.read_text(encoding="utf-8")
    updated, replacements = re.subn(
        r'(<assemblyIdentity\b[^>]*\bversion=")[^"]+(")',
        rf"\g<1>{dotted}\g<2>",
        template,
        count=1,
    )
    if replacements != 1:
        raise ValueError("Expected <assemblyIdentity version=...> in single launcher manifest")
    path.write_text(updated, encoding="utf-8", newline="\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True, help="ZIP produced by build_windows.py.")
    parser.add_argument("--output", type=Path, help="Destination EXE (defaults to dist/single-VERSION/StreamChatRecorder.exe).")
    args = parser.parse_args()
    if os.name != "nt" or platform.machine().lower() not in {"amd64", "x86_64"}:
        parser.error("Use the Windows x64 build environment.")
    version_info = runpy.run_path(str(ROOT / "lib" / "app_version.py"))
    version = version_info["DISPLAY_VERSION"]
    windows_version = version_info["WINDOWS_VERSION"]
    output = (args.output or ROOT / "dist" / f"single-{version}" / EXE_NAME).resolve()
    if output.suffix.casefold() != ".exe" or output.exists():
        parser.error("The destination must be a new .exe file.")
    framework = Path(os.environ["SystemRoot"]) / "Microsoft.NET" / "Framework64" / "v4.0.30319"
    compiler = framework / "csc.exe"
    if not compiler.is_file():
        parser.error(f"Windows .NET Framework compiler not found: {compiler}")
    payload = args.payload.resolve(strict=True)
    build = ROOT / "build"
    build.mkdir(exist_ok=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"single-{version}-", dir=build) as directory:
        staging = Path(directory)
        local_zip = staging / "payload.zip"
        shutil.copyfile(payload, local_zip)
        validate_payload(local_zip, version, windows_version)
        payload_sha = sha256(local_zip)
        write_metadata(staging / "BuildInfo.cs", version, windows_version, payload_sha)
        write_manifest(staging / "app.manifest", windows_version)
        shutil.copyfile(WRAPPER, staging / "Launcher.cs")
        shutil.copyfile(ROOT / "assets" / "icon.ico", staging / "icon.ico")
        references = ("System.IO.Compression.dll", "System.Windows.Forms.dll")
        subprocess.run(
            [str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/optimize+", "/codepage:65001",
             f"/out:{EXE_NAME}", "/win32icon:icon.ico", "/win32manifest:app.manifest",
             "/resource:payload.zip,RecorderPayload.zip,private",
             *(f"/reference:{framework / name}" for name in references), "BuildInfo.cs", "Launcher.cs"],
            cwd=staging, check=True,
        )
        with tempfile.NamedTemporaryFile(mode="wb", suffix=".partial", dir=output.parent, delete=False) as stream:
            pending = Path(stream.name)
        try:
            shutil.copyfile(staging / EXE_NAME, pending)
            pending.rename(output)
        finally:
            pending.unlink(missing_ok=True)
    print(f"Runtime ZIP SHA-256: {payload_sha}")
    print(f"Created {output} ({output.stat().st_size:,} bytes)")
    print(f"EXE SHA-256: {sha256(output)}")


if __name__ == "__main__":
    main()
