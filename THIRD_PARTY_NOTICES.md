# Third-party components

The application license applies to the project code. The following components retain their own license terms.

- **Qt, PySide6 Essentials and Shiboken6 6.12.0.** The package includes the unmodified Qt for Python runtime and its LGPL-3.0 notices. The [Qt notice](packaging/qt/licenses/NOTICE.md) gives the corresponding source links and explains how to replace the Qt runtime. In the portable package the same notice is in `_internal/licenses/Qt`.
- **TwitchDownloaderCLI 1.56.5.** The `tools` directory contains the unmodified Windows x64 executable and its `COPYRIGHT.txt` and `THIRD-PARTY-LICENSES.txt`. The source and binary archive are available with the [upstream release](https://github.com/lay295/TwitchDownloader/releases/tag/1.56.5).
- **Inter.** The preview uses Inter Regular and Inter Bold under SIL OFL 1.1. The license in `lib/assets/preview_fonts/OFL.txt` accompanies the fonts in the source tree and in the package's `_internal` directory. [Inter project](https://github.com/rsms/inter)
- **CPython, PyInstaller and Python dependencies.** The Windows package includes the Python license in `_internal/licenses/Python` and the distribution notices in `_internal`.
- **FFmpeg, FFprobe and yt-dlp.** Users supply these standalone tools. Their upstream licenses cover each installation. [FFmpeg licenses](https://ffmpeg.org/legal.html) · [yt-dlp licenses](https://github.com/yt-dlp/yt-dlp#licensing)
