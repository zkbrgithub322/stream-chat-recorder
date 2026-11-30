# -*- mode: python ; coding: utf-8 -*-

import os
import re
import runpy
import sys
from pathlib import Path
from PyInstaller.utils.hooks import copy_metadata
from PyInstaller.utils.win32.versioninfo import (
    VSVersionInfo, FixedFileInfo, StringFileInfo, StringTable, StringStruct,
    VarFileInfo, VarStruct,
)

# The GUI, CLI and Windows file properties share one version definition.
project = Path(SPECPATH)
app_version = runpy.run_path(str(project / 'lib' / 'app_version.py'))
product = 'Stream & Chat Recorder'
executable = 'StreamChatRecorder'
version_resource = VSVersionInfo(
    ffi=FixedFileInfo(
        filevers=app_version['WINDOWS_VERSION'],
        prodvers=app_version['WINDOWS_VERSION'],
        mask=0x3f, flags=0, OS=0x40004, fileType=1, subtype=0, date=(0, 0),
    ),
    kids=[
        StringFileInfo([
            StringTable('040904B0', [
                StringStruct('FileDescription', product),
                StringStruct('FileVersion', app_version['DISPLAY_VERSION']),
                StringStruct('ProductName', product),
                StringStruct('ProductVersion', app_version['APP_VERSION']),
                StringStruct('OriginalFilename', executable + '.exe'),
            ]),
        ]),
        VarFileInfo([VarStruct('Translation', [0x0409, 1200])]),
    ],
)

# Explicit resources only. User settings, media, logs and the dev history
# belong to writable storage outside the application distribution.
qml = project / 'qml'
english_catalog = Path(os.environ.get(
    'SCR_BUILD_QML_CATALOG', project / 'translations' / 'qml_en.qm'
))
resource_files = [
    *((path, 'qml') for path in sorted(qml.glob('*.qml'))),
    (qml / 'qmldir', 'qml'),
    (project / 'assets' / 'icon.ico', 'assets'),
    (project / 'assets' / 'icon.png', 'assets'),
    (english_catalog, 'translations'),
    (project / 'translations' / 'python_en.json', 'translations'),
    *((path, 'translations') for path in
      sorted((project / 'translations').glob('python_*_en.json'))),
    (project / 'CHANGELOG.md', '.'),
    (project / 'CHANGELOG.ru.md', '.'),
    *((project / 'lib' / 'assets' / 'preview_badges' / name, 'lib/assets/preview_badges')
      for name in ('mod.png', 'vip.png', 'sub.png')),
    *((path, 'lib/assets/preview_fonts') for path in (
        project / 'lib' / 'assets' / 'preview_fonts' / name
        for name in ('Inter-Regular.ttf', 'Inter-Bold.ttf', 'OFL.txt')
    )),
    *((project / 'packaging' / 'qt' / 'licenses' / name, 'licenses/Qt')
      for name in ('GPL-3.0.txt', 'LGPL-3.0.txt', 'NOTICE.md')),
    (Path(sys.base_prefix) / 'LICENSE.txt', 'licenses/Python'),
]
for source, _destination in resource_files:
    if not source.is_file():
        raise SystemExit(f'Missing public package resource: {source}')
resources = [(str(source), destination) for source, destination in resource_files]
for distribution in ('PySide6-Essentials', 'shiboken6', 'PyInstaller',
                     'aiohttp', 'aiohappyeyeballs', 'aiosignal', 'attrs',
                     'certifi', 'charset-normalizer', 'frozenlist', 'idna',
                     'multidict', 'Pillow', 'propcache', 'psutil', 'pystray',
                     'requests', 'six', 'truststore', 'urllib3', 'yarl'):
    resources += copy_metadata(distribution)

a = Analysis(
    ['stream_chat_recorder_gui.py'],
    pathex=[],
    binaries=[],
    datas=resources,
    hiddenimports=[
        'aiohttp', 'requests', 'PIL', 'pystray._win32',
        'PySide6.QtQml', 'PySide6.QtQuick', 'PySide6.QtQuickControls2', 'PySide6.QtWidgets',
    ],
    hookspath=[str(project / 'packaging' / 'qt' / 'hooks')],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'seleniumbase', 'selenium', 'undetected_chromedriver',
        'tkinter', '_tkinter', 'PIL.ImageTk', 'vod_recovery', 'vod_recovery_gui',
        'video_compressor', 'lib.qt_compressor', 'ffmpeg_downloader', 'yt_dlp',
    ],
    noarchive=False,
    optimize=0,
)
# Some dependency hooks collect installed distribution metadata independently
# of Analysis.excludes. Keep optional browser downloaders out of the EXE too.
excluded_browser_distributions = ('seleniumbase-', 'selenium-',
                                  'undetected_chromedriver-', 'undetected-chromedriver-')
a.datas = [entry for entry in a.datas if
           Path(entry[0]).name.casefold() != 'direct_url.json' and not any(
               part.lower().endswith(('.dist-info', '.egg-info'))
               and part.lower().startswith(excluded_browser_distributions)
               for part in entry[0].replace('\\', '/').split('/'))]

# Qt links the Windows ICU ABI. PyInstaller can otherwise pick up a similarly
# named app-local ICU from the build machine's PATH, with incompatible exports.
windows_icu = re.compile(r'icu(?:uc|in|dt)?[0-9]*\.dll', re.IGNORECASE)
a.binaries = [entry for entry in a.binaries if not windows_icu.fullmatch(Path(entry[0]).name)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=executable,
    version=version_resource,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(project / 'assets' / 'icon.ico'),
)

# Keep Qt DLLs and QML plugins as separate, replaceable files beside the launcher.
bundle = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=executable,
)
