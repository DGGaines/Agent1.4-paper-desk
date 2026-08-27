"""OS exclusive lock. Path is always the instance data_dir — two agents never share a lock file."""

from __future__ import annotations

import sys
from pathlib import Path

from agent1.errors import LockHeld


class ProcessLock:
    """Exclusive, non-blocking. Windows uses msvcrt; POSIX uses fcntl."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fh = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "a+", encoding="utf-8")
        try:
            if sys.platform == "win32":
                import msvcrt

                self._fh.seek(0)
                self._fh.write("lock\n")
                self._fh.flush()
                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self._fh.close()
            self._fh = None
            raise LockHeld(f"lock held at {self.path}") from exc

    def held(self) -> bool:
        return self._fh is not None

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt

                self._fh.seek(0)
                try:
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl

                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()
            self._fh = None


def lock_is_free(path: Path) -> bool:
    """Probe without keeping the lock. Used by the watchdog."""
    probe = ProcessLock(path)
    try:
        probe.acquire()
    except LockHeld:
        return False
    probe.release()
    return True
