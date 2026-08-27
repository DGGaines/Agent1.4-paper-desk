#!/usr/bin/env python3
"""Print public marks and funding. Never trades. Never sends an order."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent1.config import load_config
from agent1.market.feed import CcxtFeed
from agent1.types import PublicProbeRow


def main() -> int:
    cfg = load_config()
    feed = CcxtFeed(cfg)
    now = datetime.now(timezone.utc)
    snap = feed.fetch_snapshot(("BTC/USD", "ETH/USD"), now)
    rows: list[PublicProbeRow] = []
    for sym, mark in snap.marks.items():
        book = snap.books.get(sym)
        rows.append(
            PublicProbeRow(
                venue=",".join(mark.venues),
                symbol=sym,
                mid=mark.mid,
                bid=book.bid if book else None,
                ask=book.ask if book else None,
                funding_rate=None,
                note="public ticker",
            )
        )
    for f in snap.funding:
        print(f"FUNDING {f.venue} {f.symbol} {f.rate:.5%} at {f.ts.isoformat()}")
    for r in rows[:20]:
        print(f"{r.symbol:12} mid={r.mid} bid={r.bid} ask={r.ask} venues={r.venue}")
    print("alive", feed.venues_alive())
    print("probe done — no orders")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
