"""Exercise the single-EXE build with a clean, isolated Windows profile."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import xml.etree.ElementTree as ET

import pefile
import psutil

from build_windows import APP_NAME, ROOT
from verify_windows import NO_WINDOW, WINDOWS, require, run_cli, test_environment

EXE_NAME = f"{APP_NAME}.exe"
PRODUCT = "Stream & Chat Recorder"

QA = """
    Timer {
        interval: 100
        running: true
        repeat: true
        property bool deferred: false
        onTriggered: {
            if (!deferred) {
                if (!toolSetupDialog.opened)
                    return
                if (toolSetupDialog.title !== "Recording tools" || backend.toolSetup.state !== "missing")
                    return
                deferred = true
                toolSetupDialog.close()
                return
            }
            if (toolSetupDialog.visible)
                return
            backend.setRecordingQuality("1080")
            Qt.exit(0)
        }
    }
"""


def wait_until(check, message, timeout=20):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if check():
            return
        sleep(0.05)
    raise RuntimeError(message)


def runtime_processes(exe):
    return [process for process in psutil.process_iter(["exe"])
            if process.info["exe"] and Path(process.info["exe"]) == exe]


def verify_window_bootstrap(wrapper, installed, profile, env):
    """Request a real GUI window with a private Qt probe for clean shutdown."""
    qml = installed / "_internal" / "qml" / "Main.qml"
    original = qml.read_text(encoding="utf-8")
    anchor = "    id: window\n"
    require(anchor in original, "Main QML probe insertion point not found")
    qml.write_text(original.replace(anchor, anchor + QA, 1), encoding="utf-8")
    inner = installed / EXE_NAME
    settings = profile / "config" / "gui_settings.json"
    try:
        with subprocess.Popen([str(wrapper)], cwd=wrapper.parent, env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              creationflags=NO_WINDOW) as process:
            require(process.wait(timeout=30) == 0, "Wrapper could not start the GUI")
        wait_until(settings.is_file, "The English GUI probe did not save its isolated settings")
        wait_until(lambda: not runtime_processes(inner), "The temporary GUI probe did not exit")
        preferences = json.loads(settings.read_text(encoding="utf-8"))
        require(preferences.get("recording_quality") == "1080", "Unexpected GUI probe state")
        require(preferences.get("tool_setup_prompt_dismissed") is True,
                "The first-launch tools prompt could not be deferred")
        require(not (profile / "tools").exists(), "Tool setup ran without consent")
    finally:
        # Close only a failed GUI fixture whose executable is in this private profile.
        for process in runtime_processes(inner):
            process.terminate()
            process.wait(timeout=5)
        qml.write_text(original, encoding="utf-8")


def verify_embedded_manifest(exe: pefile.PE):
    resources = getattr(exe, "DIRECTORY_ENTRY_RESOURCE", None)
    require(resources is not None, "Missing Windows resource directory in the single EXE")
    rt_manifest = pefile.RESOURCE_TYPE["RT_MANIFEST"]
    manifest_entries = []
    for type_entry in resources.entries:
        if type_entry.id != rt_manifest or not hasattr(type_entry, "directory"):
            continue
        for name_entry in type_entry.directory.entries:
            if not hasattr(name_entry, "directory"):
                continue
            for lang_entry in name_entry.directory.entries:
                if hasattr(lang_entry, "data"):
                    manifest_entries.append(lang_entry.data.struct)
    require(len(manifest_entries) == 1,
            f"Expected exactly one embedded RT_MANIFEST resource, found {len(manifest_entries)}")
    entry = manifest_entries[0]
    text = exe.get_data(entry.OffsetToData, entry.Size).decode("utf-8-sig")
    require("requireAdministrator" not in text and "highestAvailable" not in text,
            "Single EXE manifest must not request elevation")
    root = ET.fromstring(text)
    exec_level = next(
        (el for el in root.iter()
         if el.tag == "requestedExecutionLevel" or el.tag.endswith("}requestedExecutionLevel")),
        None,
    )
    require(exec_level is not None, "Missing requestedExecutionLevel in embedded manifest")
    level = exec_level.attrib.get("level")
    ui_access = exec_level.attrib.get("uiAccess")
    require(level == "asInvoker" and ui_access == "false",
            f"Unexpected embedded manifest execution level: level={level!r}, uiAccess={ui_access!r}")
    print("Embedded Win32 manifest verified: level=asInvoker, uiAccess=false.", flush=True)


def verify_wrapper(wrapper):
    version = runpy.run_path(str(ROOT / "lib" / "app_version.py"))
    with pefile.PE(wrapper) as exe:
        fixed = exe.VS_FIXEDFILEINFO[0]
        windows_version = (*divmod(fixed.FileVersionMS, 2**16), *divmod(fixed.FileVersionLS, 2**16))
        require(exe.FILE_HEADER.Machine == 0x8664 and windows_version == version["WINDOWS_VERSION"],
                "Unexpected single-EXE architecture or version")
        verify_embedded_manifest(exe)

    with TemporaryDirectory(prefix="scr-onefile-qa-") as work:
        scratch = Path(work)
        env = test_environment(scratch, "en")
        env.update(QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software",
                   QT_QPA_FONTDIR=str(WINDOWS / "Fonts"))
        profile = scratch / "LocalAppData" / APP_NAME
        runtime = profile / "runtime"
        with ThreadPoolExecutor(max_workers=2) as pool:
            runs = list(pool.map(lambda _: run_cli(wrapper, env, "--version"), range(2)))
        require(runs == [f"{PRODUCT} {version['DISPLAY_VERSION']}\n"] * 2,
                f"Unexpected version through the outer EXE: {runs!r}")
        cached = list(runtime.iterdir())
        require(len(cached) == 1 and cached[0].is_dir(), "Concurrent first launch created multiple runtimes")
        installed = cached[0]
        print("Two cold starts succeeded with one complete runtime and CLI output.", flush=True)

        moved = scratch / "Moved application"
        moved.mkdir()
        moved_wrapper = moved / EXE_NAME
        shutil.copyfile(wrapper, moved_wrapper)
        require("--record" in run_cli(moved_wrapper, env, "--help"), "Relocated EXE did not reuse its cached runtime")
        verify_window_bootstrap(moved_wrapper, installed, profile, env)
        require(list(runtime.iterdir()) == cached, "Relocated executable repopulated the runtime")
        print("The GUI ran from a relocated EXE, reused the cache and retained a replaceable runtime.", flush=True)

        receipt = installed / ".payload-sha256"
        receipt.write_text("incomplete", encoding="ascii")
        run_cli(wrapper, env, "--version")
        repairs = list(runtime.glob(installed.name + "-repair-*"))
        require(len(repairs) == 1 and (repairs[0] / EXE_NAME).is_file() and receipt.read_text() == "incomplete",
                "Recovery failed to prepare a fresh runtime while preserving existing files")
        run_cli(wrapper, env, "--version")
        require(list(runtime.glob(installed.name + "-repair-*")) == repairs, "Warm repair was not reused")
        print("An incomplete runtime was preserved and repaired in a separate directory.", flush=True)


if __name__ == "__main__":
    verify_wrapper(Path(sys.argv[1]).resolve(strict=True))
