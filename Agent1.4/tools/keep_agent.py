#!/usr/bin/env python3
"""Watchdog. Restart paper only. Refuse if live.enabled. No trade confirmations."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent1.config import default_config_path, load_config, peek_live_enabled
from agent1.errors import ConfigError
from agent1.heartbeat import heartbeat_age_s
from agent1.lock import lock_is_free


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--once", action="store_true")
    p.add_argument("--config", type=Path, default=None)
    args = p.parse_args(argv)
    cfg_path = args.config or default_config_path()
    try:
        live = peek_live_enabled(cfg_path)
    except ConfigError as exc:
        print(f"REFUSE: cannot read config — {exc}", file=sys.stderr)
        return 3
    if live:
        print("REFUSE: live.enabled is true — watchdog will not restart anything", file=sys.stderr)
        return 3
    cfg = load_config(cfg_path)
    now = datetime.now(timezone.utc)
    age = heartbeat_age_s(cfg.heartbeat_path(), now)
    stale = age is None or age > cfg.instance.heartbeat_stale_seconds
    free = lock_is_free(cfg.lock_path())
    if not stale:
        print(f"heartbeat fresh ({age:.0f}s)")
        return 0
    if not free:
        print("heartbeat stale but lock is held — not restarting")
        return 0
    if not args.once:
        print("stale and free; pass --once to restart paper")
        return 0
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = str(pythonw) if pythonw.exists() else sys.executable
    cmd = [exe, str(ROOT / "main.py"), "--config", str(cfg_path), "--no-browser"]
    print("restarting paper:", " ".join(cmd))
    subprocess.Popen(cmd, cwd=str(ROOT), env=os.environ.copy(), close_fds=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
