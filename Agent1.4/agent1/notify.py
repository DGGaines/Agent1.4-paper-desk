"""Alerts only for halt, hard error, or lock conflict. Never a trade confirmation."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path


class Notifier:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _write(self, kind: str, message: str) -> None:
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        line = f"{stamp} | {kind} | {message}\n"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line)
        print(line, end="", file=sys.stderr)

    def halt(self, message: str) -> None:
        self._write("HALT", message)

    def hard_error(self, message: str) -> None:
        self._write("ERROR", message)

    def lock_conflict(self, message: str) -> None:
        self._write("LOCK", message)
