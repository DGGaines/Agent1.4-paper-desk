"""Keep the machine awake while the agent runs. Windows only; Linux/mac is a no-op."""

from __future__ import annotations

import sys
from types import TracebackType


# ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED | ES_AWAYMODE_REQUIRED
_WIN_STAY_AWAKE = 0x80000000 | 0x00000001 | 0x00000002 | 0x00000040
_WIN_CLEAR = 0x80000000


def rearm() -> None:
    """Pulse stay-awake each scan. Windows can drop the flag after idle."""
    if sys.platform != "win32":
        return
    import ctypes

    ctypes.windll.kernel32.SetThreadExecutionState(_WIN_STAY_AWAKE)


class SleepGuard:
    """Enter: tell Windows not to sleep. Exit: allow sleep again. Safe to nest-fail."""

    def __init__(self) -> None:
        self._armed = False

    def prevent_sleep(self) -> None:
        if sys.platform != "win32":
            return
        rearm()
        self._armed = True

    def allow_sleep(self) -> None:
        if sys.platform != "win32" or not self._armed:
            self._armed = False
            return
        import ctypes

        ctypes.windll.kernel32.SetThreadExecutionState(_WIN_CLEAR)
        self._armed = False

    def __enter__(self) -> "SleepGuard":
        self.prevent_sleep()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.allow_sleep()
