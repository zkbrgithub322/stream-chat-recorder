# Release notes

## [v1.1.6] — 2026-12-13

- Chat compositing now preserves smooth 60 FPS video after 30 FPS Twitch prerolls, avoids frozen silent tails after timestamp discontinuities, and keeps consistent stereo audio across mono/stereo transitions.
- Removed duplicate technical log lines when chat rendering automatically switches to offline badge and emote loading.

## [v1.1.5] — 2026-12-05

- Session reprocessing now shows the live stage (preparing, rendering chat, compositing), part number, and a progress bar with the percentage on the right — inside the Sessions dialog, on the streamer's card, and on a compact clickable panel in the main window after closing Sessions.

## [v1.1.4] — 2026-12-05

- Fixed a chat rendering failure where TwitchDownloader exited without creating a chat video after receiving empty badge or emote responses from Twitch. When that happens, the app now fetches badges and emotes itself, completes rendering in offline mode, and records detailed renderer errors in the log.

## [v1.1.3] — 2026-12-03

- Fixed menu icons disappearing after closing and reopening the channel actions or Sessions cleanup menu.

## [v1.1.2] — 2026-12-03

- Added minimalist color-coded icons to every action in the channel menu and the Sessions cleanup menu so items are easier to scan at a glance.

## [v1.1.1] — 2026-12-03

- Fixed an unhandled error popup when the launcher is force-closed through Windows Task Manager, ensuring child recording or wait workers exit cleanly while saving already captured footage.

## [v1.1.0] — 2026-12-02

- Added per-channel auto-recording when monitored streamers go live, plus a confirmation prompt before disabling chat capture.
- Added optional cleanup to remove verified source videos or recording-folder logs and temp files, along with recording and processing status notifications.

## [v1.0.0] — 2026-12-01

- Record live Twitch streams with optional chat, saved channels and configurable video quality.
- Manage recordings and reprocess chat in a Windows app that follows the system display language.
