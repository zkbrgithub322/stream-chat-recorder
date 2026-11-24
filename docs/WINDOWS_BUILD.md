# Build the Windows package

Use Windows x64 with Python 3.13. Install the build dependencies in a virtual environment.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
```

Download the pinned [TwitchDownloaderCLI 1.56.5 Windows x64 archive](https://github.com/lay295/TwitchDownloader/releases/download/1.56.5/TwitchDownloaderCLI-1.56.5-Windows-x64.zip). Its SHA-256 is `8b1b0695f2b1b6bf0d2535fab4b84032951cded8cf4078dfdf4d58e391c813a0`. The build checks this hash and includes the unmodified executable and both license notices. [Release and source](https://github.com/lay295/TwitchDownloader/releases/tag/1.56.5)

```powershell
.\.venv\Scripts\python.exe scripts\build_windows.py --twitchdownloader-archive PATH_TO_ARCHIVE
```

The build verifies the application directory and writes a ZIP and SHA-256 file to `dist`. Keep the executable beside its `_internal` and `tools` directories. See the README for the separately installed FFmpeg and yt-dlp tools.
