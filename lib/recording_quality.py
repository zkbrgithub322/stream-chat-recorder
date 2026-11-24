"""Live recording quality preferences shared by the launcher and CLI."""

DEFAULT_RECORDING_QUALITY = "auto"
RECORDING_QUALITIES = (DEFAULT_RECORDING_QUALITY, "720", "1080", "1440")


def live_format_args(quality):
    if quality not in RECORDING_QUALITIES:
        raise ValueError(f"Unknown live recording quality: {quality}")
    if quality == DEFAULT_RECORDING_QUALITY:
        return []

    # Prefer the highest rendition up to the selected resolution, or the
    # smallest available rendition above it. Twitch's source preference can
    # otherwise outrank a rendition at the requested resolution.
    return ["--format", "b/bv*+ba", "--format-sort-force", "--format-sort", f"res:{quality}"]
