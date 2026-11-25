# Stream & Chat Recorder contributor guide

## Scope and user data

- Keep changes in this repository. The Windows app records live Twitch video and can record, render, and overlay chat. Treat other checkouts as separate projects.
- Protect active recordings, waits for a channel to go live, and post-processing. Check the application and relevant child processes before running an integration check or replacing a build. Leave running user processes and their files alone. Build into a separate directory when the current package is in use.
- Use temporary profiles and recording destinations in checks. Point `STREAMCHATRECORDER_DATA_DIR` and `STREAMCHATRECORDER_DOWNLOAD_DIR` at isolated paths as needed. A test may stop only its own identified child processes. Keep archived raw chats under `logs/raw_chats` intact.
- The Windows profile lives under `%LOCALAPPDATA%\StreamChatRecorder`. Keep personal settings, channel lists, session journals, media, caches, logs, credentials, and donation drafts outside commits and packages.

## Code map

| Area | Entry points |
| --- | --- |
| Windows GUI and English/Russian interface | `stream_chat_recorder_gui.py`, `lib/qt_launcher.py`, `qml/`, `lib/i18n.py`, `translations/` |
| Recording, network routes, and status | `stream_chat_recorder.py`, `lib/recording_runtime.py`, `lib/connection_policy.py`, `lib/launcher_recording.py` |
| Chat and session recovery | `lib/chat_recorder.py`, `lib/chat_position_editor.py`, `lib/recording_session.py`, `lib/recording_sessions.py` |
| Profile files, recording tools, and Windows packaging | `lib/app_paths.py`, `lib/tool_setup.py`, `StreamChatRecorder.spec`, `packaging/`, `scripts/` |

Keep recorder events such as `[LIFECYCLE]` compatible with GUI parsing. Preserve UUID-based session ownership, original recordings, and raw chat inputs during retry or recovery.

## Changes and verification

- Use English for code and contributor documentation. Update English and Russian interface text together and check both languages when changing the UI. Keep the two READMEs and release notes aligned when editing them.
- `lib/app_version.py` is the common version source for the GUI, CLI, and Windows executables. Follow SemVer for releases and use the three-component display version.
- Run `python -X utf8 -m unittest discover -s tests -v` in the project environment. For capture and recovery changes, use `tests/local_hls_smoke.py` and `tests/local_session_recovery_smoke.py` as applicable. Both use synthetic media and list their prerequisites in the module docstrings.
- Verify a changed Windows package on a fresh profile. For packaging and tool setup changes, check first launch, missing-tool downloads, and the second launch without manually installed tools on `PATH`. Report any checks that could not run.

## Windows release assets

Follow the [Windows build guide](docs/WINDOWS_BUILD.md). Build and verify the application folder with `scripts/build_windows.py`. Use its ZIP as input to `scripts/build_single_windows.py` for the standalone EXE. Generate the separate source-with-build ZIP from the matching committed revision and verified application folder using `scripts/build_source_archive.py`. In that ZIP, keep `_internal` next to the EXE.

Keep versioned binaries out of Git history. Check the asset contents and hashes before distribution. Preserve the MIT project license and [third-party notices](THIRD_PARTY_NOTICES.md), including the Qt license files and corresponding source information. Keep Qt libraries replaceable in the runtime directory. Recording tools downloaded from their publishers retain their own licenses and are stored in the Windows profile.

Prepare builds locally unless the user authorizes publication. Publishing to GitHub, including pushing commits or release tags and uploading assets, requires explicit authorization.
