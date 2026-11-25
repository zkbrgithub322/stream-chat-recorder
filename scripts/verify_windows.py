"""Verify an isolated copy of the portable Windows package."""

import ctypes as c
from ctypes import wintypes as w
import json
import locale
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import uuid

import pefile
from PIL import Image
from PyInstaller.archive.readers import CArchiveReader

from build_windows import APP_NAME, PACKAGE_DOCS, ROOT


DISPLAY_NAME = "Stream & Chat Recorder"
NO_WINDOW = 0x08000000
WAIT_TIMEOUT = 0x102
WINDOWS = Path(os.environ["SystemRoot"])


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def verify_package(bundle, version, *, verify_qml=True):
    exe = bundle / f"{APP_NAME}.exe"
    runtime = bundle / "_internal"
    require(
        {item.name for item in bundle.iterdir()} == {exe.name, "_internal", *PACKAGE_DOCS},
        "Unexpected files at the package root",
    )

    with pefile.PE(str(exe), fast_load=True) as pe:
        pe.parse_data_directories([pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
        fixed = pe.VS_FIXEDFILEINFO[0]
        file_version = (*divmod(fixed.FileVersionMS, 2**16), *divmod(fixed.FileVersionLS, 2**16))
        expected_version = (*map(int, version.split(".")), 0)
        require(pe.FILE_HEADER.Machine == 0x8664 and file_version == expected_version,
                f"Unexpected Windows architecture or version: {file_version}")
        strings = {key: value for entries in pe.FileInfo for resource in entries
                   for table in getattr(resource, "StringTable", ()) for key, value in table.entries.items()}
        require(strings.get(b"ProductName") == DISPLAY_NAME.encode()
                and strings.get(b"ProductVersion") == version.encode(),
                "Unexpected Windows executable metadata")

    archive = CArchiveReader(str(exe)).open_embedded_archive("PYZ.pyz")
    require({"stream_chat_recorder", "lib.qt_launcher", "lib.tool_setup"}.issubset(archive.toc),
            "Missing recorder modules in the package")
    require(not any(name.split(".")[0] in {
        "vod_recovery", "vod_recovery_gui", "video_compressor", "selenium",
        "seleniumbase", "undetected_chromedriver", "tkinter", "_tkinter",
    } for name in archive.toc), "Unexpected development modules in the package")

    for name in (
        "qml/Main.qml", "qml/ToolSetupDialog.qml", "translations/qml_en.qm", "translations/python_en.json",
        "CHANGELOG.md", "CHANGELOG.ru.md", "translations/python_tools_en.json",
        "assets/icon.ico", "PySide6/plugins/platforms/qwindows.dll",
        "PySide6/translations/qtbase_ru.qm", "licenses/Qt/NOTICE.md",
        "licenses/Python/LICENSE.txt", "lib/assets/preview_fonts/OFL.txt",
    ):
        require((runtime / name).is_file(), f"Missing package resource: {name}")
    if verify_qml:
        for qml in (ROOT / "qml").iterdir():
            if qml.is_file() and (qml.suffix == ".qml" or qml.name == "qmldir"):
                require((runtime / "qml" / qml.name).read_bytes() == qml.read_bytes(),
                        f"Packaged QML differs from checkout: {qml.name}")
    for path in runtime.rglob("*"):
        relative = path.relative_to(runtime)
        parts = {part.casefold() for part in relative.parts}
        lower = path.name.casefold()
        require(not parts.intersection({"config", "logs", "sessions", "cache", ".git", "handoffs"})
                and lower not in {"direct_url.json", "libcrypto-3-x64.dll", "libssl-3-x64.dll",
                                  "ffmpeg.exe", "ffprobe.exe", "yt-dlp.exe", "twitchdownloadercli.exe"}
                and not re.fullmatch(r"icu(?:uc|in|dt)?[0-9]*\.dll", lower)
                and "selenium" not in lower and "undetected_chromedriver" not in lower,
                f"Unexpected package content: {relative}")


def test_environment(scratch, language):
    environment = {key: value for key, value in os.environ.items() if not key.upper().startswith(
        ("PYTHON", "PYINSTALLER", "_PYI", "QT_", "QML_", "QML2_", "STREAMCHATRECORDER_", "VODRECOVERY_")
    )}
    environment.update(
        PATH=os.pathsep.join(map(str, (WINDOWS / "System32", WINDOWS))),
        LOCALAPPDATA=str(scratch / "LocalAppData"),
        STREAMCHATRECORDER_DOWNLOAD_DIR=str(scratch / "media"),
        STREAMCHATRECORDER_LOCALE=language,
        TEMP=str(scratch), TMP=str(scratch),
        PYINSTALLER_RESET_ENVIRONMENT="1",
        QT_FORCE_STDERR_LOGGING="1",
        HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1",
        ALL_PROXY="http://127.0.0.1:1", NO_PROXY="",
    )
    return environment


def run_cli(exe, env, *args):
    result = subprocess.run(
        [str(exe), *args], cwd=exe.parent, env=env, check=False,
        capture_output=True, encoding="utf-8", errors="replace",
        timeout=40, creationflags=NO_WINDOW,
    )
    require(result.returncode == 0, f"{args} failed: {result.stdout} {result.stderr}")
    return result.stdout


QML_CHECK = """
    function smokeFind(item, name) {
        if (item.objectName === name)
            return item
        for (const child of item.children || []) {
            const match = smokeFind(child, name)
            if (match)
                return match
        }
        return null
    }

    Timer {
        interval: 150
        running: true
        repeat: true
        property bool checkingCredits: false
        property bool checkedTools: false
        onTriggered: {
            if (!checkedTools) {
                if (backend.toolSetup.state === "checking")
                    return
                const title = EXPECTED_LANGUAGE === "ru" ? "Инструменты для записи" : "Recording tools"
                if (backend.toolSetup.state !== "missing" || toolSetupDialog.title !== title
                        || backend.toolSetup.tools.length !== 4) {
                    console.error("Expected the missing-tools prompt.", backend.toolSetup.state, toolSetupDialog.title)
                    Qt.exit(35)
                    return
                }
                if (!EXPECT_SAVED && !toolSetupDialog.opened)
                    return
                if (EXPECT_SAVED && toolSetupDialog.visible) {
                    console.error("The tool prompt reopened after being deferred.")
                    Qt.exit(36)
                    return
                }
                checkedTools = true
                toolSetupDialog.close()
                return
            }
            if (toolSetupDialog.visible)
                return
            if (checkingCredits) {
                if (!creditsDialog.opened)
                    return
                const petal = smokeFind(creditsDialog.contentItem, "dedicationPetal")
                const support = smokeFind(creditsDialog.footer, "supportProjectButton")
                const russian = EXPECTED_LANGUAGE === "ru"
                if (Boolean(petal && petal.visible) !== russian ||
                        !support || support.text !== (russian ? "Поддержать проект" : "Support the project")) {
                    console.error("Expected localized credits and Russian-only dedication.",
                                  Boolean(petal && petal.visible), support && support.text)
                    Qt.exit(31)
                    return
                }
                Qt.exit(0)
                return
            }
            if (backend.uiLanguage !== EXPECTED_LANGUAGE || settingsDialog.title !== EXPECTED_SETTINGS) {
                console.error("Expected localized settings.", backend.uiLanguage, settingsDialog.title)
                Qt.exit(30)
                return
            }
            if (EXPECT_SAVED) {
                if (channelList.count !== 1 || backend.settings.recording_quality !== "720" ||
                        !backend.hasAlinaDedication) {
                    console.error("Expected saved streamer and recording quality.", channelList.count,
                                  backend.settings.recording_quality, backend.hasAlinaDedication)
                    Qt.exit(32)
                    return
                }
            } else {
                if (channelList.count !== 0 || backend.settings.recording_quality !== "auto") {
                    console.error("Expected a fresh empty profile.", channelList.count,
                                  backend.settings.recording_quality)
                    Qt.exit(33)
                    return
                }
                backend.addChannel("alinadef")
                backend.setRecordingQuality("720")
                if (!backend.hasAlinaDedication || backend.settings.recording_quality !== "720") {
                    console.error("Failed to change fixture settings.")
                    Qt.exit(34)
                    return
                }
            }
            checkingCredits = true
            creditsDialog.open()
        }
    }
"""


def verify_persistence(exe, scratch, qml, original):
    original_bundle = exe.parent.resolve(strict=True)
    relocated_bundle = (scratch / "Relocated Stream Chat Recorder").resolve()
    require(original_bundle.parent == relocated_bundle.parent == scratch.resolve(strict=True),
            "Persistence check must stay inside its test directory")
    for language, settings_title in (("en", "Settings"), ("ru", "Настройки")):
        profile = scratch / language
        profile.mkdir()
        env = test_environment(profile, language)
        env.update(QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software",
                   QT_QPA_FONTDIR=str(WINDOWS / "Fonts"))
        for saved in (False, True):
            fixture = QML_CHECK.replace("EXPECTED_LANGUAGE", json.dumps(language)).replace(
                "EXPECTED_SETTINGS", json.dumps(settings_title, ensure_ascii=False)
            ).replace("EXPECT_SAVED", json.dumps(saved))
            qml.write_text(original.replace("    id: window\n", "    id: window\n" + fixture, 1),
                           encoding="utf-8")
            if saved:
                original_bundle.rename(relocated_bundle)
                try:
                    run_cli(relocated_bundle / exe.name, env)
                finally:
                    relocated_bundle.rename(original_bundle)
            else:
                run_cli(exe, env)
        data = profile / "LocalAppData" / APP_NAME
        histories = list(data.rglob("streamers_history.json"))
        settings = list(data.rglob("gui_settings.json"))
        require(len(histories) == len(settings) == 1, "Fixture data was written outside the test profile")
        require("alinadef" in histories[0].read_text(encoding="utf-8"),
                "Saved streamer is missing on disk")
        preferences = json.loads(settings[0].read_text(encoding="utf-8"))
        require(preferences["recording_quality"] == "720", "Saved recording quality is missing on disk")
        require(preferences.get("tool_setup_prompt_dismissed") is True,
                "Deferring the prompt did not persist")
        require(not (data / "tools").exists(), "Tool setup ran without consent")
        print(f"{language}: first-launch tools prompt deferred, localized credits, and profile preserved after relocation",
              flush=True)
    qml.write_text(original, encoding="utf-8")


class StartupInfo(c.Structure):
    _fields_ = [
        ("cb", w.DWORD), ("lpReserved", w.LPWSTR), ("lpDesktop", w.LPWSTR), ("lpTitle", w.LPWSTR),
        ("dwX", w.DWORD), ("dwY", w.DWORD), ("dwXSize", w.DWORD), ("dwYSize", w.DWORD),
        ("dwXCountChars", w.DWORD), ("dwYCountChars", w.DWORD), ("dwFillAttribute", w.DWORD),
        ("dwFlags", w.DWORD), ("wShowWindow", w.WORD), ("cbReserved2", w.WORD),
        ("lpReserved2", w.LPVOID), ("hStdInput", w.HANDLE), ("hStdOutput", w.HANDLE), ("hStdError", w.HANDLE),
    ]


class ProcessInfo(c.Structure):
    _fields_ = [("hProcess", w.HANDLE), ("hThread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


def win_function(dll, name, restype, *argtypes):
    function = getattr(dll, name)
    function.restype = restype
    function.argtypes = argtypes
    return function


def verify_native_windows(exe, scratch, version):
    user = c.WinDLL("user32", use_last_error=True)
    kernel = c.WinDLL("kernel32", use_last_error=True)
    create_desktop = win_function(user, "CreateDesktopW", w.HANDLE, w.LPCWSTR, w.LPCWSTR,
                                 w.LPVOID, w.DWORD, w.DWORD, w.LPVOID)
    close_desktop = win_function(user, "CloseDesktop", w.BOOL, w.HANDLE)
    create = win_function(kernel, "CreateProcessW", w.BOOL, w.LPCWSTR, w.LPWSTR,
                          w.LPVOID, w.LPVOID, w.BOOL, w.DWORD, w.LPVOID, w.LPCWSTR,
                          c.POINTER(StartupInfo), c.POINTER(ProcessInfo))
    close_handle = win_function(kernel, "CloseHandle", w.BOOL, w.HANDLE)
    wait = win_function(kernel, "WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD)
    terminate = win_function(kernel, "TerminateProcess", w.BOOL, w.HANDLE, w.UINT)
    process_exit = win_function(kernel, "GetExitCodeProcess", w.BOOL, w.HANDLE, c.POINTER(w.DWORD))
    callback_type = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    enum_desktop = win_function(user, "EnumDesktopWindows", w.BOOL, w.HANDLE, callback_type, w.LPARAM)
    owner_pid = win_function(user, "GetWindowThreadProcessId", w.DWORD, w.HWND, c.POINTER(w.DWORD))
    title_text = win_function(user, "GetWindowTextW", c.c_int, w.HWND, w.LPWSTR, c.c_int)
    close_window = win_function(user, "PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    windows_ui_language = win_function(kernel, "GetUserDefaultUILanguage", w.WORD)
    windows_locale = locale.windows_locale.get(windows_ui_language(), "en")
    system_language = "ru" if windows_locale.split("_", 1)[0].casefold() == "ru" else "en"

    native = scratch / "native"
    native.mkdir()
    frame = native / "preview.png"
    Image.new("RGB", (640, 360), (39, 48, 63)).save(frame)
    desktop_name = "StreamChatRecorder-QA-" + uuid.uuid4().hex
    desktop = create_desktop(desktop_name, None, None, 0, 0x10000000, None)
    if not desktop:
        raise c.WinError(c.get_last_error())
    titles = []
    try:
        for language, scale in (("en", "1"), ("ru", "2")):
            env = test_environment(native, language)
            env.update(QT_QPA_PLATFORM="windows", QT_SCALE_FACTOR=scale)
            if language == system_language:
                env.pop("STREAMCHATRECORDER_LOCALE")
            block = c.create_unicode_buffer("\0".join(
                f"{key}={value}" for key, value in sorted(env.items(), key=lambda item: item[0].casefold())
            ) + "\0\0")
            cases = (
                ([], f"{DISPLAY_NAME} {version}"),
                (["--chat-gui", "qa", str(frame)], "редактор" if language == "ru" else "editor"),
            )
            for args, expected in cases:
                startup = StartupInfo()
                startup.cb = c.sizeof(startup)
                startup.lpDesktop = desktop_name
                command = c.create_unicode_buffer(subprocess.list2cmdline([str(exe), *args]))
                child = ProcessInfo()
                if not create(str(exe), command, None, None, False, NO_WINDOW | 0x400,
                              c.cast(block, w.LPVOID), str(exe.parent), c.byref(startup), c.byref(child)):
                    raise c.WinError(c.get_last_error())
                close_handle(child.hThread)
                try:
                    windows = []

                    @callback_type
                    def visit_window(window, _):
                        pid = w.DWORD()
                        owner_pid(window, c.byref(pid))
                        if pid.value == child.pid:
                            title = c.create_unicode_buffer(256)
                            if title_text(window, title, len(title)):
                                windows.append((window, title.value))
                        return True

                    matched = None
                    deadline = monotonic() + 20
                    while wait(child.hProcess, 100) == WAIT_TIMEOUT and monotonic() < deadline:
                        windows.clear()
                        enum_desktop(desktop, visit_window, 0)
                        matched = next(((window, title) for window, title in windows
                                        if expected.casefold() in title.casefold()), None)
                        if matched:
                            break
                    require(matched, f"Missing native window {language} {args!r}. Titles: {windows}")
                    window, title = matched
                    require(close_window(window, 0x10, 0, 0), f"Could not close the QA window: {title}")
                    require(wait(child.hProcess, 5000) == 0, f"QA process did not close: {title}")
                    status = w.DWORD()
                    require(process_exit(child.hProcess, c.byref(status)) and status.value == 0,
                            f"Native QA process failed: {title} ({status.value})")
                    titles.append((language, scale, title))
                finally:
                    if wait(child.hProcess, 0) == WAIT_TIMEOUT:
                        terminate(child.hProcess, 1)  # Only the process we created on this private desktop.
                        wait(child.hProcess, 5000)
                    close_handle(child.hProcess)
    finally:
        close_desktop(desktop)
    print(f"Native launcher and chat editor: {titles}", flush=True)


def main():
    bundle = Path(sys.argv[1]).resolve(strict=True)
    version = runpy.run_path(str(ROOT / "lib" / "app_version.py"))["DISPLAY_VERSION"]
    verify_package(bundle, version)
    with TemporaryDirectory(prefix="streamchatrecorder-qa-") as directory:
        scratch = Path(directory)
        staged = scratch / APP_NAME
        shutil.copytree(bundle, staged)
        exe = staged / f"{APP_NAME}.exe"
        qml = staged / "_internal" / "qml" / "Main.qml"
        original = qml.read_text(encoding="utf-8")
        require("    id: window\n" in original, "Missing QML test insertion point")
        env = test_environment(scratch, "en")
        require(run_cli(exe, env, "--version").strip() == f"{DISPLAY_NAME} {version}",
                "Unexpected version from the executable")
        help_output = run_cli(exe, env, "--help")
        require("--record" in help_output and "--wait" in help_output and "--recover" not in help_output,
                "Unexpected public command line options")
        verify_persistence(exe, scratch, qml, original)
        verify_native_windows(exe, scratch, version)
    print("Windows package verified", flush=True)


if __name__ == "__main__":
    main()
