"""Second-pass hostile-review rejects. Each test fails on the OLD behavior."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agent1.broker.paper import PaperBroker
from agent1.clock import AgentLoop, snapshot_is_live
from agent1.config import peek_live_enabled
from agent1.errors import ConfigError, VenueIOError
from agent1.heartbeat import read_heartbeat, stamp_heartbeat
from agent1.journal import Journal
from agent1.lock import ProcessLock
from agent1.market.feed import FakeFeed
from agent1.notify import Notifier
from agent1.persist import DurableRecorder
from agent1.risk.engine import check_exit, flatten_now, max_hold_warning
from agent1.store.sqlite import Store
from agent1.types import Book, Mark, MarketSnapshot, Position, Side
from tests.conftest import make_bars, rising

NOW = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)


def _pos(**kwargs) -> Position:
    base = dict(
        symbol="ETH/USD",
        side=Side.BUY,
        qty=1.0,
        entry_price=100.0,
        entry_time=NOW, high_water=100.0,
        strategy="sma_trend",
    )
    base.update(kwargs)
    return Position(**base)


def _mark(sym="ETH/USD", mid=100.0, now=NOW) -> Mark:
    return Mark(sym, mid, ("kraken", "coinbase"), now)


def _loop(tmp_cfg, tmp_path, feed, broker=None, now=NOW):
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    broker = broker or PaperBroker(tmp_cfg, cash=5000)
    loop = AgentLoop(tmp_cfg, feed, broker, store, rec, Notifier(tmp_path / "a.txt"), now_fn=lambda: now)
    return loop, broker, store


# --- 1. Flatten-now uses the fillable bid ---


def test_flatten_now_uses_bid_not_mid_when_book_exists(tmp_cfg):
    pos = _pos(qty=2.0)
    marks = {"ETH/USD": _mark(mid=100.0)}
    books = {"ETH/USD": Book("ETH/USD", "kraken", bid=90.0, ask=110.0, ts=NOW)}
    flat = flatten_now((pos,), marks, 1000.0, tmp_cfg.slip_rate(), tmp_cfg.fee_rate(), books=books)
    expect = 1000.0 + 2.0 * 90.0 * (1.0 - tmp_cfg.fee_rate())
    assert abs(flat.equity - expect) < 1e-9
    # Old mid*(1-slip) is kinder than the bid in a dump.
    old = 1000.0 + 2.0 * 100.0 * (1.0 - tmp_cfg.slip_rate()) * (1.0 - tmp_cfg.fee_rate())
    assert flat.equity < old



# --- 2. Universe fallback stares at Bitcoin ---


class EmptyTopFeed:
    """top_volume_symbols returns (). Must not become a successful BTC-only scan."""

    def __init__(self, snapshot: MarketSnapshot) -> None:
        self.snapshot = snapshot
        self.requested: list[tuple[str, ...]] = []

    def fetch_snapshot(self, symbols: tuple[str, ...], now, pulse=None):
        self.requested.append(tuple(symbols))
        return self.snapshot

    def list_kraken_spots(self):
        return frozenset(self.snapshot.marks)

    def top_volume_symbols(self, n: int) -> tuple[str, ...]:
        return ()

    def venues_alive(self):
        return ()


def test_empty_top_volume_does_not_scan_only_btc(tmp_cfg, tmp_path):
    marks = {
        "BTC/USD": _mark("BTC/USD", 110.0),
        "ETH/USD": _mark("ETH/USD", 20.0),
        "SOL/USD": _mark("SOL/USD", 20.0),
    }
    bars = {
        "BTC/USD": make_bars(rising(30, 100, 0.1), symbol="BTC/USD"),
        "ETH/USD": make_bars(rising(30, 19, 0.05), symbol="ETH/USD"),
        "SOL/USD": make_bars(rising(30, 19, 0.05), symbol="SOL/USD"),
    }
    btc_4h = make_bars(rising(60, 100, 0.2), symbol="BTC/USD", tf="4h")
    snap = MarketSnapshot(marks, {}, (), btc_4h, bars, {"BTC/USD": btc_4h}, NOW)
    feed = EmptyTopFeed(snap)
    loop, broker, _ = _loop(tmp_cfg, tmp_path, feed)
    broker.set_cash(5000)
    out = loop.step_or_sit_out()
    # FILL_MODEL: empty top with no cache sits out. Do not scan only BTC/ETH.
    assert out is None
    assert feed.requested == []


def test_top_volume_cache_reused_when_later_empty(tmp_cfg):
    feed = FakeFeed(
        MarketSnapshot({}, {}, (), (), {}, {}, NOW),
        frozenset(),
        ("BTC/USD", "ETH/USD", "SOL/USD"),
    )
    first = feed.top_volume_symbols(40)
    assert "SOL/USD" in first
    feed.top = ()
    reused = feed.top_volume_symbols(40)
    assert reused == first
    assert "SOL/USD" in reused


# --- 3. Dead tape crash-loop ---


class FlipDeadFeed:
    def __init__(self, good) -> None:
        self.good = good
        self.n = 0
        self.top = tuple(good.marks)

    def fetch_snapshot(self, symbols, now, pulse=None):
        self.n += 1
        if self.n == 1:
            raise VenueIOError("kraken", "dead tape")
        return self.good

    def list_kraken_spots(self):
        return frozenset(self.good.marks)

    def top_volume_symbols(self, n):
        return self.top[:n]

    def venues_alive(self):
        return ("kraken",)


def test_run_forever_style_sits_out_then_completes(tmp_cfg, tmp_path):
    stale = datetime(2026, 1, 1, tzinfo=timezone.utc)
    stamp_heartbeat(tmp_cfg.heartbeat_path(), stale)
    marks = {
        "BTC/USD": _mark("BTC/USD", 110.0),
        "ETH/USD": _mark("ETH/USD", 20.0),
    }
    bars = {
        "BTC/USD": make_bars(rising(30, 100, 0.1), symbol="BTC/USD"),
        "ETH/USD": make_bars(rising(30, 19, 0.05), symbol="ETH/USD"),
    }
    btc_4h = make_bars(rising(60, 100, 0.2), symbol="BTC/USD", tf="4h")
    snap = MarketSnapshot(marks, {}, (), btc_4h, bars, {"BTC/USD": btc_4h}, NOW)
    feed = FlipDeadFeed(snap)
    loop, broker, _ = _loop(tmp_cfg, tmp_path, feed)
    broker.set_cash(5000)
    first = loop.step_or_sit_out()
    assert first is None
    hb = read_heartbeat(tmp_cfg.heartbeat_path())
    assert hb is not None
    assert hb.ts == stale
    second = loop.step_or_sit_out()
    assert second is not None
    hb2 = read_heartbeat(tmp_cfg.heartbeat_path())
    assert hb2 is not None
    assert hb2.ts == NOW


# --- 4. MEDs ---


def test_winner_past_max_hold_is_not_sold(tmp_cfg):
    later = NOW + timedelta(hours=tmp_cfg.risk.max_hold_hours + 1)
    pos = _pos(entry_time=NOW)
    mark = _mark(mid=130.0)
    book = Book("ETH/USD", "kraken", bid=129.0, ask=131.0, ts=later)
    reason = check_exit(pos, mark, later, (), tmp_cfg, book)
    assert not reason.should_exit
    warn = max_hold_warning(pos, later, tmp_cfg)
    assert warn is not None
    assert "not a sell" in warn


def test_lone_ticker_empty_bars_is_not_live():
    snap = MarketSnapshot(
        marks={"ETH/USD": _mark("ETH/USD", 100.0)},
        books={},
        funding=(),
        btc_4h_bars=(),
        bars={},
        bars_4h={},
        as_of=NOW,
    )
    assert snapshot_is_live(snap) is False
    live = MarketSnapshot(
        marks={"ETH/USD": _mark("ETH/USD", 100.0)},
        books={},
        funding=(),
        btc_4h_bars=(),
        bars={"ETH/USD": make_bars(rising(4, 100, 0.1), symbol="ETH/USD")},
        bars_4h={},
        as_of=NOW,
    )
    assert snapshot_is_live(live) is True



def test_peek_live_enabled_raises_on_broken_yaml(tmp_path):
    broken = tmp_path / "bad.yaml"
    broken.write_text("live: [unterminated\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        peek_live_enabled(broken)
    missing = tmp_path / "nope.yaml"
    with pytest.raises(ConfigError):
        peek_live_enabled(missing)


def test_watchdog_refuses_unreadable_config(tmp_path):
    broken = tmp_path / "bad.yaml"
    broken.write_text("{ not: [yaml", encoding="utf-8")
    from tools.keep_agent import main

    rc = main(["--once", "--config", str(broken)])
    assert rc == 3
