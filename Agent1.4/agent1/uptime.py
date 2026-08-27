"""Process up / down clocks for the AGENT banner. Boot stamp only — not a heartbeat."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from agent1.config import Config
from agent1.heartbeat import read_heartbeat, write_json


def uptime_path(cfg: Config) -> Path:
    return cfg.data_dir / "uptime.json"


@dataclass(frozen=True)
class UptimeView:
    up_s: float
    down_s: float
    live: bool


def _parse_ts(raw: str) -> datetime | None:
    try:
        ts = datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


def stamp_boot(cfg: Config, now: datetime) -> UptimeView:
    """After the lock is held. Keep the book's first started_at. Never reset on restart."""
    now = now.astimezone(timezone.utc)
    hb = read_heartbeat(cfg.heartbeat_path())
    gap = 0.0
    if hb is not None:
        gap = max(0.0, (now - hb.ts).total_seconds())
    path = uptime_path(cfg)
    started = now
    last_down = gap
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = None
        if isinstance(raw, dict):
            prev = _parse_ts(str(raw.get("started_at") or ""))
            if prev is not None:
                started = prev
                last_down = gap
    payload = {
        "started_at": started.isoformat(),
        "pid": os.getpid(),
        "last_down_s": last_down,
    }
    write_json(path, payload)
    up = max(0.0, (now - started).total_seconds())
    return UptimeView(up_s=up, down_s=last_down, live=True)


def view(cfg: Config, now: datetime, heartbeat_age_s: float, stale: bool) -> UptimeView:
    now = now.astimezone(timezone.utc)
    path = uptime_path(cfg)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        down = heartbeat_age_s if stale and heartbeat_age_s >= 0 else 0.0
        return UptimeView(up_s=0.0, down_s=max(0.0, down), live=not stale)
    if not isinstance(raw, dict):
        return UptimeView(up_s=0.0, down_s=0.0, live=not stale)
    started = _parse_ts(str(raw.get("started_at") or ""))
    try:
        last_down = float(raw.get("last_down_s") or 0.0)
    except (TypeError, ValueError):
        last_down = 0.0
    if last_down < 0:
        last_down = 0.0
    try:
        boot_pid = int(raw.get("pid") or 0)
    except (TypeError, ValueError):
        boot_pid = 0
    if started is None:
        return UptimeView(up_s=0.0, down_s=last_down, live=not stale)
    hb = read_heartbeat(cfg.heartbeat_path())
    if hb is None or (boot_pid and hb.pid and hb.pid != boot_pid):
        # No pulse, or a pulse from a different process than the one that booted.
        # A stale pulse is still stale: the banner must never claim the desk is
        # running just because two pids failed to match.
        up = max(0.0, (now - started).total_seconds())
        if stale:
            age = heartbeat_age_s if heartbeat_age_s >= 0 else last_down
            return UptimeView(up_s=up, down_s=max(0.0, age), live=False)
        return UptimeView(up_s=up, down_s=last_down, live=True)
    if stale:
        up = max(0.0, (hb.ts - started).total_seconds())
        age = heartbeat_age_s if heartbeat_age_s >= 0 else max(0.0, (now - hb.ts).total_seconds())
        return UptimeView(up_s=up, down_s=age, live=False)
    up = max(0.0, (now - started).total_seconds())
    return UptimeView(up_s=up, down_s=last_down, live=True)
