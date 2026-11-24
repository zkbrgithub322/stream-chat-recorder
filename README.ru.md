# Stream & Chat Recorder

[English](README.md)

Приложение для Windows, которое записывает эфиры Twitch с чатом или без. Можно сохранять каналы, запускать запись сразу или ждать выхода в эфир. Качество записи и положение чата настраиваются. В окне **«Сессии»** можно открыть прошлую запись или повторить обработку.

## Быстрый запуск

1. Распакуйте ZIP для Windows x64 в доступную для записи папку. Каталог `_internal` должен лежать рядом с `StreamChatRecorder.exe`.
2. Установите [yt-dlp](https://github.com/yt-dlp/yt-dlp#installation) и [FFmpeg](https://ffmpeg.org/download.html), включая `ffprobe`. Добавьте их в `PATH` или положите `yt-dlp.exe`, `ffmpeg.exe` и `ffprobe.exe` в папку `tools` рядом с программой. TwitchDownloaderCLI для рендера чата входит в ZIP.
3. Откройте `StreamChatRecorder.exe`, добавьте канал Twitch и нажмите **«Запись»** или **«Ждать»**.

При русском языке интерфейса Windows приложение запускается на русском. В остальных случаях используется английский. Список каналов, настройки и сессии сохраняются в `%LOCALAPPDATA%/StreamChatRecorder` и доступны после обновления программы. Видео сохраняется в выбранной вами папке.

## Разработка

См. [руководство по сборке Windows](docs/WINDOWS_BUILD.md). Исходный код проекта доступен под [лицензией MIT](LICENSE). Внешние компоненты сохраняют [свои лицензии](THIRD_PARTY_NOTICES.md).

Проект вырос из расширения VodRecovery для записи эфиров. Спасибо [Shishkebaboo](https://github.com/ArdianaLeek/VodRecovery), [MacielG1](https://github.com/MacielG1/VodRecovery), Codex и Gemini.
