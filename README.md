# Stream & Chat Recorder

[Русский](README.ru.md)

A Windows app for recording live Twitch streams with or without chat. Save channels, record immediately, or wait for a channel to go live. Choose the recording quality, set the chat overlay layout, and use **Sessions** to open or reprocess previous recordings.

## Start

1. Extract the Windows x64 ZIP to a writable folder and keep `_internal` beside `StreamChatRecorder.exe`.
2. Install [yt-dlp](https://github.com/yt-dlp/yt-dlp#installation) and [FFmpeg](https://ffmpeg.org/download.html), including `ffprobe`. Put the tools on `PATH`, or copy `yt-dlp.exe`, `ffmpeg.exe`, and `ffprobe.exe` into the package's `tools` folder. The Windows ZIP includes TwitchDownloaderCLI for chat rendering.
3. Open `StreamChatRecorder.exe`, add a Twitch channel, and select **Record** or **Wait**.

The app starts in Russian when the Windows display language is Russian and in English otherwise. Your channels, settings, and session history are stored under `%LOCALAPPDATA%/StreamChatRecorder`. When moving or replacing the application folder, your profile stays in that location. Recordings remain in the folder you select.

## Build and contribute

See the [Windows build guide](docs/WINDOWS_BUILD.md). Project source is available under the [MIT license](LICENSE). Bundled components retain their [own notices](THIRD_PARTY_NOTICES.md).

The project originated as a live-recording extension of VodRecovery. Thanks to [Shishkebaboo](https://github.com/ArdianaLeek/VodRecovery), [MacielG1](https://github.com/MacielG1/VodRecovery), Codex, and Gemini.
