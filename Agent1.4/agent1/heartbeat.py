"""Process heartbeat. Stamped by AgentLoop.step, never by the status page."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass(frozen=True)
class Heartbeat:
    ts: datetime
    pid: int


def write_json(path: Path, payload: object) -> None:
    """Write JSON. Retry the swap; OneDrive lock must not kill the paper week."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload)
    tmp = path.with_suffix(".json.tmp")
    last_exc: OSError | None = None
    for attempt in range(6):
        try:
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(path)
            return
        except OSError as exc:
            last_exc = exc
            time.sleep(0.05 * (attempt + 1))
    try:
        path.write_text(text, encoding="utf-8")
        last_exc = None
    except OSError as exc:
        last_exc = exc
    try:
        tmp.unlink(missing_ok=True)
    except OSError:
        pass
    if last_exc is not None:
        raise last_exc


def stamp_heartbeat(path: Path, now: datetime) -> None:
    payload = {"ts": now.astimezone(timezone.utc).isoformat(), "pid": os.getpid()}
    try:
        write_json(path, payload)
    except OSError:
        # Desk pulse must not take down the book.
        return


def read_heartbeat(path: Path) -> Heartbeat | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict) or "ts" not in raw:
        return None
    try:
        ts = datetime.fromisoformat(str(raw["ts"]))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        pid = int(raw.get("pid", 0))
    except (TypeError, ValueError):
        return None
    return Heartbeat(ts=ts, pid=pid)


def heartbeat_age_s(path: Path, now: datetime) -> float | None:
    hb = read_heartbeat(path)
    if hb is None:
        return None
    return max(0.0, (now.astimezone(timezone.utc) - hb.ts).total_seconds())
