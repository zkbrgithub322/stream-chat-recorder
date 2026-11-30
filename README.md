# Stream & Chat Recorder

[Читать по-русски](README.ru.md)

Record live Twitch streams on Windows. Add the channels you follow, start recording a broadcast or let the app wait for it to go live, and optionally save the conversation alongside the video.

![Stream & Chat Recorder main window](docs/screenshots/main-en.png)

## ⬇ Download

| In GitHub Releases | What's inside |
| --- | --- |
| **StreamChatRecorder.exe** | The ready-to-run Windows x64 app. Put the single EXE in a folder of your choice and open it. |
| **StreamChatRecorder-…-source-with-windows-x64.zip** | The source code and a runnable Windows build. Extract the whole archive and keep `_internal` beside `StreamChatRecorder.exe`. |
| **Source code (zip / tar.gz)** | GitHub's snapshot of the files tracked at the release tag. Use the ZIP above if you want the source and a ready-to-run EXE together. |

The single EXE unpacks its Qt runtime in your Windows profile. Both Windows builds check for tools when you first open the app. If any are missing, **Recording tools** explains what each one does and asks whether to install it. Choose **Install** to download from the publishers and see progress, or **Later** to return from **Settings → Recording tools**. Downloads need internet access. Verified tools stay in your Windows profile and are available on the next launch. [About GitHub Releases](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases)

## 🎬 Record your first stream

1. Open the app. If **Recording tools** appears, set up the missing tools before your first stream. Add a Twitch channel by username or link.
2. Choose **Record chat** and your preferred **Quality**. Use the **Chat** button on a channel card to preview and position its chat overlay.
3. Select **Record** to start from the current live point, or **Wait** to start automatically once the channel goes live.
4. Open **Sessions** to find the finished recording, open its folder, or retry chat processing for a saved session.

## What you can do

- **Manage your channels.** Save and pin channels, set a recording folder for each channel, and receive visual and sound alerts when a saved channel goes live.
- **Choose recording quality.** Use Auto or prefer 720p, 1080p, or 1440p (2K). The final resolution depends on the formats Twitch makes available for that broadcast.
- **Customize the chat.** Turn off chat capture globally or for individual channels. In the editor you can preview an overlay or a side panel and adjust its position, size, opacity, and text.
- **Manage recordings.** Find sessions by channel, date, or UUID. Open the video or try processing the chat again from the saved data.
- **Choose a connection route.** Use proxy detection or connect directly through Windows. System-level VPNs and tunnels may apply in either mode.
- **Keep the app in the background.** The settings include system tray behavior and launch at Windows sign-in.

![Chat layout editor](docs/screenshots/chat-editor-en.png)

## Language and storage

The app uses Russian when the Windows display language is Russian, and English otherwise. The version button opens the release history in the same language.

Channels, settings and session history live in `%LOCALAPPDATA%\StreamChatRecorder`. Moving or replacing the EXE preserves this profile. Videos go to **Downloads** by default, or to the recording folder you choose.

## Build and contribute

See the Windows build guide for building the app and packaging both release downloads. The contributor guide covers testing and repository conventions. [Windows build guide](docs/WINDOWS_BUILD.md) · [Contributor guide](AGENTS.md)

Project source is available under MIT. Qt and PySide6 use LGPL-3.0, and the packaged libraries are replaceable. [MIT license](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)

## Thanks

This project grew out of a live recording extension for VodRecovery. Thanks to Shishkebaboo and MacielG1 for the projects it grew from, and to Codex and Gemini for their work on Stream & Chat Recorder. [VodRecovery](https://github.com/ArdianaLeek/VodRecovery) · [MacielG1's fork](https://github.com/MacielG1/VodRecovery)

## Support

If you find Stream & Chat Recorder useful, you can support the author and future updates:

- **DonatePay:** https://www.donatepay.ru/don/1546110
- **DonationAlerts:** https://dalink.to/zkbrgithub322
- **Bitcoin (BTC):** `bc1qak76e3002gefergddus7ldd44jl4nm50q8anp2`
- **Ethereum (ETH / ERC-20):** `0xEb6B64ecA23f1dA3D66D513ADC13116cAb428Fa8`
- **Tron (TRX / TRC-20):** `TCy6UC24iZYHvKtABffmDwsU5NWLg1ucys`
