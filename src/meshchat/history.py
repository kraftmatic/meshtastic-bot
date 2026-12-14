"""Persistent chat history for meshChat.

Stored as plain text at $XDG_STATE_HOME/meshchat/history.log
(default ~/.local/state/meshchat/history.log), one line per message:

    2026-12-11 14:02 <BaseStation> anyone copy?
    2026-12-11 14:02 -- bot enabled

Override location/format knobs via the [chat] section of config.toml:

    [chat]
    file = "~/my-history.log"
    lines = 300        # how many lines to replay on startup
"""

from __future__ import annotations

import os
from pathlib import Path

XDG_STATE = Path(
    os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")
)
DEFAULT_HISTORY_PATH = XDG_STATE / "meshchat" / "history.log"

MAX_FILE_LINES = 1000  # when the file exceeds this, trim to TRIM_TO_LINES
TRIM_TO_LINES = 500


def load_history(path: Path, max_lines: int) -> list[str]:
    """Return the last `max_lines` of the log for replay on startup."""
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8").splitlines()[-max_lines:]


class HistoryLogger:
    """Append-only writer; flushes every line so history survives any exit."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._trim()
        self._file = path.open("a", encoding="utf-8")

    def write(self, line: str) -> None:
        self._file.write(line + "\n")
        self._file.flush()

    def close(self) -> None:
        if not self._file.closed:
            self._file.close()

    def _trim(self) -> None:
        if not self.path.exists():
            return
        lines = self.path.read_text(encoding="utf-8").splitlines()
        if len(lines) > MAX_FILE_LINES:
            self.path.write_text(
                "\n".join(lines[-TRIM_TO_LINES:]) + "\n", encoding="utf-8"
            )
