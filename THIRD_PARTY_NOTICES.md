# Third-party components

The application license applies to the project code. The following components retain their own license terms.

- **Qt, PySide6 Essentials and Shiboken6 6.12.0.** The Windows build includes the unmodified Qt for Python runtime under LGPL-3.0. The license texts, corresponding source directions and replacement instructions are in `_internal/licenses/Qt` inside the build. The single-EXE launcher keeps the same directories under `%LOCALAPPDATA%\StreamChatRecorder\runtime` after first launch. [Qt notice in the source tree](packaging/qt/licenses/NOTICE.md)
- **Inter.** The preview uses Inter Regular and Inter Bold under SIL OFL 1.1. The license in `lib/assets/preview_fonts/OFL.txt` accompanies the fonts in the source tree and in the build's `_internal` directory. [Inter project](https://github.com/rsms/inter)
- **CPython, PyInstaller and Python dependencies.** The Windows build includes the Python license in `_internal/licenses/Python` and the distribution notices in `_internal`.
- **FFmpeg, FFprobe, yt-dlp and TwitchDownloaderCLI.** The Windows application uses these as separate executables. It retrieves missing tools directly from their publishers and preserves notices from the download archives. Each tool remains subject to its own license terms. [FFmpeg licenses](https://ffmpeg.org/legal.html) · [yt-dlp licenses](https://github.com/yt-dlp/yt-dlp#licensing) · [TwitchDownloaderCLI release and notices](https://github.com/lay295/TwitchDownloader/releases/tag/1.56.5)
