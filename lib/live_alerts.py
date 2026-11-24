"""Track confirmed Twitch live transitions for the launcher's saved channels."""

from collections.abc import Iterable


class LiveAlertTracker:
    def __init__(self):
        self._statuses: dict[str, tuple[bool | None, str | None]] = {}

    def set_channels(self, logins: Iterable[str]) -> None:
        normalized = (login.strip().lower().lstrip("@#") for login in logins)
        self._statuses = {login: self._statuses.get(login, (None, None)) for login in normalized}

    def observe(self, info_by_login: dict[str, dict]) -> list[dict]:
        """Return newly live channels. Missing status leaves the last sample intact."""
        alerts = []
        for login, info in info_by_login.items():
            if login not in self._statuses:
                continue
            is_live = info.get("is_live")
            if not isinstance(is_live, bool):
                continue
            was_live, previous_id = self._statuses[login]
            stream_id = info.get("stream_id")
            if not isinstance(stream_id, str) or not stream_id:
                stream_id = None
            changed_stream = stream_id is not None and previous_id is not None and stream_id != previous_id
            if is_live and (was_live is False or changed_stream):
                alerts.append(info)
            self._statuses[login] = is_live, (stream_id or previous_id) if is_live else None
        return alerts
