# Stream & Chat Recorder contributor guide

- Keep changes scoped to this repository. Use English for code and contributor documentation. Update the English and Russian interface text together.
- Protect running captures, watch jobs and post-processing. Leave a user's running process and media alone. When a running instance uses the current package, build into a separate output directory.
- Use separate test profiles via `STREAMCHATRECORDER_DATA_DIR` and put generated media under a temporary directory. Preserve raw chat archives in `logs/raw_chats`.
- Keep configuration, channels, sessions, caches, logs, credentials and donation drafts outside packages and commits. The standard profile directory is `%LOCALAPPDATA%/StreamChatRecorder`.
- Run the Python test suite and check both languages. Verify packaged startup and the recording path against local fixtures. Build and verify a complete package using the Windows build guide.
- Use the MIT license for project code and preserve third-party notices. `lib/app_version.py` defines the app, CLI and Windows executable version.
