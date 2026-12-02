"""Shared version for GUI, CLI, and Windows EXE metadata.

The release workflow is defined in the repository root AGENTS.md.
"""

MAJOR = 1
MINOR = 1
PATCH = 1
BUILD = 0

VERSION_INFO = (MAJOR, MINOR, PATCH)

DISPLAY_VERSION = f"{MAJOR}.{MINOR}.{PATCH}"
APP_VERSION = DISPLAY_VERSION
WINDOWS_VERSION = (MAJOR, MINOR, PATCH, BUILD)
