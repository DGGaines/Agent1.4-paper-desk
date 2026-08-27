#!/usr/bin/env python3
"""Install the paper watchdog and keep this PC awake on AC. Paper only."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEEP = ROOT / "tools" / "keep_agent.py"
TASK = "Agent1KeepPaper"


def _run(cmd: list[str]) -> tuple[int, str]:
    p = subprocess.run(cmd, capture_output=True, text=True)
    out = (p.stdout or "") + (p.stderr or "")
    return p.returncode, out.strip()


def main() -> int:
    if sys.platform != "win32":
        print("watchdog install is Windows-only")
        return 0
    py = sys.executable
    tr = f'"{py}" "{KEEP}" --once'
    code, out = _run(
        [
            "schtasks",
            "/Create",
            "/TN",
            TASK,
            "/SC",
            "MINUTE",
            "/MO",
            "3",
            "/F",
            "/RL",
            "LIMITED",
            "/IT",
            "/TR",
            tr,
        ]
    )
    print(out or f"schtasks {TASK} exit {code}")
    for cmd in (
        ["powercfg", "/change", "standby-timeout-ac", "0"],
        ["powercfg", "/change", "hibernate-timeout-ac", "0"],
        ["powercfg", "-attributes", "SUB_BUTTONS", "LIDACTION", "-ATTRIB_HIDE"],
        ["powercfg", "/SETACVALUEINDEX", "SCHEME_CURRENT", "SUB_BUTTONS", "LIDACTION", "0"],
        ["powercfg", "/SETACTIVE", "SCHEME_CURRENT"],
    ):
        c, o = _run(cmd)
        if o:
            print(o)
        if c != 0:
            print("powercfg skip:", " ".join(cmd), "exit", c)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
