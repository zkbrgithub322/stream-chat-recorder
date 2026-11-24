# Stream & Chat Recorder

[Русский](README.ru.md)

A Windows app for recording live Twitch streams with or without chat. Save channels, record immediately, or wait for a channel to go live. Choose the recording quality, set the chat overlay layout, and use **Sessions** to open or reprocess previous recordings.

## Start

1. Download `StreamChatRecorder.exe` for Windows x64 from **Releases** and put it in any folder you can access.
2. Open the EXE, add a Twitch channel, and select **Record** or **Wait**.

The EXE unpacks its Qt runtime into your Windows profile on first launch. As needed for recording and chat rendering, the app downloads missing copies of yt-dlp, FFmpeg, FFprobe, and TwitchDownloaderCLI from their publishers. The first download needs an internet connection. The app verifies downloads and reuses the saved tools on subsequent runs.

The app starts in Russian when the Windows display language is Russian and in English otherwise. Your channels, settings, and session history are stored under `%LOCALAPPDATA%\StreamChatRecorder` and remain available after moving or replacing the EXE. Recordings remain in the folder you select.

## Build and contribute

The `*-source-with-windows-x64.zip` release asset contains source code and a runnable Windows build. Extract the whole archive and keep `_internal` beside the EXE. GitHub's automatically generated **Source code** archives contain the tracked files from the release tag. [GitHub Releases documentation](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases)

See the [Windows build guide](docs/WINDOWS_BUILD.md). Project source is available under the [MIT license](LICENSE). The app uses Qt and PySide6 under LGPL-3.0 with replaceable libraries. [Third-party notices](THIRD_PARTY_NOTICES.md)

The project originated as a live-recording extension of VodRecovery. Thanks to [Shishkebaboo](https://github.com/ArdianaLeek/VodRecovery), [MacielG1](https://github.com/MacielG1/VodRecovery), Codex, and Gemini.
