"""Shared fixtures. Network is never required."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agent1.config import load_config
from agent1.types import Bar


def _load(tmp_path: Path, src: str, instance: str):
    cfg_path = tmp_path / f"config.{instance}.yaml"
    cfg_path.write_text(src, encoding="utf-8")
    env = {
        "MODE": "paper",
        "ALLOW_LIVE": "false",
        "AGENT1_DATA_DIR": str(tmp_path / "data"),
        "AGENT1_INSTANCE": instance,
    }
    return load_config(cfg_path, env=env)


@pytest.fixture
def tmp_cfg(tmp_path: Path):
    """1d paper fixture. Loads config.paper.yaml (15 seats, $250, 1/bar)."""
    import re
    root = Path(__file__).resolve().parent.parent
    src = (root / "config.paper.yaml").read_text(encoding="utf-8")
    src = re.sub(r"^  seats: \d+$", "  seats: 15", src, flags=re.M)
    src = re.sub(r"^  max_trades_per_day: \d+$", "  max_trades_per_day: 30", src, flags=re.M)
    src = re.sub(r"^  pair_lock_after_stop_candles: \d+$", "  pair_lock_after_stop_candles: 12", src, flags=re.M)
    src = re.sub(r"^  top_n_by_volume: \d+$", "  top_n_by_volume: 40", src, flags=re.M)
    return _load(tmp_path, src, "test")


def make_bars(
    closes: list[float],
    *,
    start: datetime | None = None,
    symbol: str = "ETH/USD",
    tf: str = "1d",
    volume: float = 2000.0,
    volumes: list[float] | None = None,
    hi_frac: float = 0.002,
    lo_frac: float = 0.002,
) -> tuple[Bar, ...]:
    t0 = start or datetime(2026, 6, 1, tzinfo=timezone.utc)
    if tf.endswith("d") and tf[:-1].isdigit():
        step = timedelta(days=int(tf[:-1]))
    elif tf == "4h":
        step = timedelta(hours=4)
    else:
        step = timedelta(hours=1)
    out: list[Bar] = []
    for i, c in enumerate(closes):
        o = closes[i - 1] if i else c
        h = max(o, c) * (1.0 + hi_frac)
        lo = min(o, c) * (1.0 - lo_frac)
        vol = volumes[i] if volumes is not None else volume
        open_t = t0 + step * i
        out.append(
            Bar(
                symbol=symbol,
                timeframe=tf,
                open_time=open_t,
                close_time=open_t + step,
                open=float(o),
                high=float(h),
                low=float(lo),
                close=float(c),
                volume=float(vol),
                closed=True,
            )
        )
    return tuple(out)


def rising(n: int, start: float = 100.0, step: float = 0.35) -> list[float]:
    return [start + i * step for i in range(n)]


def falling(n: int, start: float = 200.0, step: float = 0.8) -> list[float]:
    return [start - i * step for i in range(n)]


def sine_range(n: int, mid: float = 100.0, amp: float = 1.2) -> list[float]:
    import math
    return [mid + amp * math.sin(i / 2.5) for i in range(n)]


def tight(n: int, mid: float = 100.0) -> list[float]:
    import math
    return [mid + 0.04 * math.sin(i / 6.0) for i in range(n)]


def ok_mark(symbol: str = "ETH/USD", mid: float = 100.0, now: datetime | None = None):
    from agent1.types import Mark
    t = now or datetime(2026, 6, 1, tzinfo=timezone.utc)
    return Mark(symbol, mid, ("kraken", "coinbase"), t)
