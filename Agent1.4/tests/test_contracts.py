"""Contracts that must fail on the old behavior: lock, refuse, dead tape, named types."""

from __future__ import annotations

import math
import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest

from agent1.broker.paper import PaperBroker
from agent1.clock import AgentLoop, snapshot_is_live
from agent1.errors import InsufficientCash, MarksIncomplete, NoSeat, PersistError, VenueIOError
from agent1.heartbeat import read_heartbeat, stamp_heartbeat
from agent1.journal import Journal
from agent1.lock import ProcessLock
from agent1.market.feed import FakeFeed
from agent1.notify import Notifier
from agent1.persist import DurableRecorder
from agent1.risk.engine import can_enter, lock_after_exit
from agent1.store.sqlite import Store
from agent1.strategy.engine import evaluate
from agent1.treasury import apply_unapplied_events, deposit, ensure_seed
from agent1.types import (
    Action,
    Book,
    CapitalMode,
    CapitalState,
    DayState,
    Decision,
    FlattenNowEquity,
    Mark,
    MarketSnapshot,
    OrderIntent,
    Position,
    RankedCandidate,
    Regime,
    RegimeName,
    ScanTick,
    Side,
    Signal,
    StrategyResult,
    TickCommit,
    TreasuryKind,
)
from tests.conftest import make_bars, rising


NOW = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)


def _tick(now=NOW, cash=5000.0, positions=(), fills=()):
    return TickCommit(
        as_of=now,
        fills=fills,
        positions=positions,
        decisions=(),
        candle_keys=(),
        scan=ScanTick(now, 0, 0, 0, 0, RegimeName.TREND, False, False, (), 0),
        day=DayState(now.date().isoformat(), 5000, False, 0, False, 0.0),
        cash=cash,
        pair_locks=(),
        capital=CapitalState(CapitalMode.NORMAL, cash, 5000, 1.0, "ok"),
        heartbeat_ts=now,
    )


def _loop(tmp_cfg, tmp_path, snap, broker=None):
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    broker = broker or PaperBroker(tmp_cfg, cash=5000)
    feed = FakeFeed(snap, kraken_spots=frozenset(snap.marks), top=tuple(snap.marks), alive=("kraken",))
    loop = AgentLoop(tmp_cfg, feed, broker, store, rec, Notifier(tmp_path / "a.txt"), now_fn=lambda: NOW)
    return loop, broker, store


def test_store_concurrent_lock_does_not_corrupt(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    store.write_tick(_tick(cash=100.0))
    errors: list[BaseException] = []
    done = {"n": 0}

    def writer(n: int) -> None:
        try:
            for i in range(40):
                store.write_cash(100.0 + n + i * 0.01)
                store.set_meta(f"k{n}", str(i))
                got = store.load_cash()
                assert got is not None
                _ = store.load_positions()
                _ = store.meta(f"k{n}")
                store.write_tick(_tick(cash=float(100 + n)))
                _ = store.load_fills()
        except BaseException as exc:
            errors.append(exc)
        done["n"] += 1

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert errors == []
    assert done["n"] == 2
    cash = store.load_cash()
    assert cash is not None
    assert math.isfinite(cash)
    # Last writer wins; the book is readable and not a torn row.
    assert store.load_positions() == ()


def test_execute_refuses_buy_that_spends_past_cash(tmp_cfg):
    book = Book("ETH/USD", "kraken", bid=99.0, ask=101.0, ts=NOW)
    mark = Mark("ETH/USD", 100.0, ("kraken",), NOW)
    broker = PaperBroker(tmp_cfg, cash=10.0)
    with pytest.raises(InsufficientCash) as ei:
        broker.execute(OrderIntent("ETH/USD", Side.BUY, 1.0, "t", "sma_trend"), book, mark, NOW, None)
    assert ei.value.need > ei.value.have
    assert broker.cash() == 10.0
    assert broker.positions() == ()


def test_execute_ghost_sell_raises_noseat(tmp_cfg):
    book = Book("ETH/USD", "kraken", bid=99.0, ask=101.0, ts=NOW)
    mark = Mark("ETH/USD", 100.0, ("kraken",), NOW)
    broker = PaperBroker(tmp_cfg, cash=5000)
    with pytest.raises(NoSeat) as ei:
        broker.execute(OrderIntent("ETH/USD", Side.SELL, 1.0, "ghost", "sma_trend"), book, mark, NOW, None)
    assert ei.value.symbol == "ETH/USD"
    assert broker.cash() == 5000
    assert broker.positions() == ()


def test_dead_feed_raises_not_empty_snapshot(tmp_cfg):
    import threading

    import ccxt

    from agent1.market.candles import CandleCache
    from agent1.market.feed import CcxtFeed, _SoftBan

    feed = object.__new__(CcxtFeed)
    feed._cfg = tmp_cfg
    feed._ccxt = ccxt
    feed._locks = {"kraken": threading.Lock()}
    feed._bans = {"kraken": _SoftBan()}
    feed._candles = CandleCache()
    feed._bar_cache = {}
    feed._alive = set()

    class Dead:
        def fetch_tickers(self):
            raise OSError("all venues down")

        def fetch_ohlcv(self, *a, **k):
            raise OSError("all venues down")

    feed._ex = {"kraken": Dead()}
    with pytest.raises(VenueIOError):
        feed.fetch_snapshot(("BTC/USD",), NOW)
    assert feed.venues_alive() == ()


def test_bad_symbol_does_not_soft_ban_venue(tmp_cfg):
    import threading

    import ccxt

    from agent1.market.candles import CandleCache
    from agent1.market.feed import CcxtFeed, _SoftBan, _is_missing_symbol, _soft_ban_hit

    assert _is_missing_symbol(ccxt.BadSymbol("no market"), ccxt) is True
    assert _soft_ban_hit(ccxt.BadSymbol("no market"), ccxt) is False

    feed = object.__new__(CcxtFeed)
    feed._cfg = tmp_cfg
    feed._ccxt = ccxt
    feed._locks = {"kraken": threading.Lock()}
    feed._bans = {"kraken": _SoftBan()}
    feed._candles = CandleCache()
    feed._bar_cache = {}
    feed._alive = set()

    class Missing:
        def fetch_ohlcv(self, *a, **k):
            raise ccxt.BadSymbol("kraken does not have market symbol FAKE/USD")

    feed._ex = {"kraken": Missing()}
    bars = feed._ohlcv("FAKE/USD", "1h", NOW)
    assert bars == ()
    assert feed._bans["kraken"].failures == 0


def test_zero_nan_prices_are_dropped(tmp_cfg):
    import threading

    from agent1.market.candles import CandleCache
    from agent1.market.feed import CcxtFeed, _SoftBan

    now = NOW
    feed = object.__new__(CcxtFeed)
    feed._cfg = tmp_cfg
    import ccxt

    feed._ccxt = ccxt
    feed._locks = {"kraken": threading.Lock()}
    feed._bans = {"kraken": _SoftBan()}
    feed._candles = CandleCache()
    feed._bar_cache = {}
    feed._alive = set()

    class Mixed:
        def fetch_tickers(self):
            return {
                "ETH/USD": {"bid": 0.0, "ask": 0.0, "last": 0.0},
                "BTC/USD": {"bid": float("nan"), "ask": float("nan"), "last": float("nan")},
                "SOL/USD": {"bid": 19.0, "ask": 21.0, "last": 20.0},
            }

        def fetch_ohlcv(self, *a, **k):
            return []

    feed._ex = {"kraken": Mixed()}
    snap = feed.fetch_snapshot(("ETH/USD", "BTC/USD", "SOL/USD"), now)
    assert "ETH/USD" not in snap.marks
    assert "BTC/USD" not in snap.marks
    assert "SOL/USD" in snap.marks
    assert snap.marks["SOL/USD"].mid == 20.0


def test_named_types_used_at_call_sites(tmp_cfg):
    import inspect

    from agent1.clock import AgentLoop as Loop

    src = inspect.getsource(Loop._ranked_buys)
    assert "RankedCandidate" in src
    assert "lock_after_exit" not in inspect.getsource(Loop._ranked_buys)
    sell = inspect.getsource(Loop._sell)
    assert "lock_after_exit" in sell
    assert "lock_after_loss" not in sell
    assert "_next_open_print" not in inspect.getsource(Loop._ranked_buys)
    assert not hasattr(Loop, "_next_open_print")
    cand = RankedCandidate(1.0, Signal("X", Side.BUY, "r", "s", 1.0), Decision(NOW, "X", RegimeName.TREND, "s", Action.BUY, "r", ""), None)
    assert cand.strength == 1.0


def test_lock_after_exit_is_strictly_after_signal_close(tmp_cfg):
    now = datetime(2026, 6, 1, 15, 30, tzinfo=timezone.utc)
    signal_close = datetime(2026, 6, 1, 16, 0, tzinfo=timezone.utc)
    lock = lock_after_exit("ETH/USD", now, tmp_cfg, "exit", signal_close=signal_close)
    assert lock.until > signal_close


class _ConnProxy:
    """Wrap sqlite3.Connection so tests can intercept commit/execute. Attrs on Connection are read-only."""

    def __init__(self, real, boom_sql: str | None = None, count_commit: dict | None = None):
        self._real = real
        self._boom_sql = boom_sql
        self._count_commit = count_commit

    def cursor(self):
        return _CursorProxy(self._real.cursor(), self._boom_sql)

    def commit(self):
        if self._count_commit is not None:
            self._count_commit["n"] += 1
        return self._real.commit()

    def rollback(self):
        return self._real.rollback()

    def execute(self, *a, **k):
        return self._real.execute(*a, **k)

    def __getattr__(self, name):
        return getattr(self._real, name)


class _CursorProxy:
    def __init__(self, inner, boom_sql: str | None):
        self._r = inner
        self._boom_sql = boom_sql

    def execute(self, sql, params=None):
        if self._boom_sql and self._boom_sql in str(sql):
            import sqlite3

            raise sqlite3.Error("crash before applied_id")
        if params is None:
            return self._r.execute(sql)
        return self._r.execute(sql, params)

    def __getattr__(self, name):
        return getattr(self._r, name)


def test_treasury_apply_is_one_commit(tmp_cfg, tmp_path):
    store = Store(tmp_path / "t.sqlite")
    ensure_seed(store, tmp_cfg, NOW)
    store.write_tick(_tick())
    broker = PaperBroker(tmp_cfg, cash=5000)
    from agent1.types import TreasuryEventDraft

    draft_id_before = int(store.meta("treasury_applied_id") or 0)
    store.write_treasury(
        TreasuryEventDraft(NOW, TreasuryKind.DEPOSIT, 250.0, "wire", "unapplied"),
        cash_after=None,
        mark_applied=False,
    )
    commits = {"n": 0}
    store._conn = _ConnProxy(store._conn, count_commit=commits)
    apply_unapplied_events(store, broker, tmp_cfg)
    assert commits["n"] == 1
    assert broker.cash() == 5250.0
    assert abs((store.load_cash() or 0) - 5250.0) < 1e-9
    applied = int(store.meta("treasury_applied_id") or 0)
    assert applied > draft_id_before
    apply_unapplied_events(store, broker, tmp_cfg)
    assert broker.cash() == 5250.0


def test_treasury_crash_between_old_writes_rolls_back(tmp_cfg, tmp_path):
    store = Store(tmp_path / "t.sqlite")
    ensure_seed(store, tmp_cfg, NOW)
    store.write_tick(_tick(cash=5000.0))
    cash0 = store.load_cash()
    id0 = store.meta("treasury_applied_id")
    store._conn = _ConnProxy(store._conn, boom_sql="treasury_applied_id")
    with pytest.raises(PersistError):
        store.apply_treasury_cash(9999.0, 99)
    # Restore a working wrapper so reads use the real connection after rollback.
    store._conn = store._conn._real
    assert store.load_cash() == cash0
    assert store.meta("treasury_applied_id") == id0


def test_no_silent_skip_after_can_enter_missing_mark(tmp_cfg, tmp_path, monkeypatch):
    marks = {
        "BTC/USD": Mark("BTC/USD", 110.0, ("kraken", "coinbase"), NOW),
        # ETH has bars (so it is evaluated) but no mark — must be an explicit skip.
    }
    bars = {
        "ETH/USD": make_bars(rising(30, 19, 0.05), symbol="ETH/USD", tf="1d"),
        "BTC/USD": make_bars(rising(30, 100, 0.1), symbol="BTC/USD", tf="1d"),
    }
    btc_4h = make_bars(rising(60, 100, 0.2), symbol="BTC/USD", tf="4h")
    snap = MarketSnapshot(marks, {}, (), btc_4h, bars, {"BTC/USD": btc_4h}, NOW)
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    broker = PaperBroker(tmp_cfg, cash=5000)
    feed = FakeFeed(snap, frozenset({"ETH/USD", "BTC/USD"}), ("ETH/USD", "BTC/USD"), ("kraken",))

    def fake_eval(symbol, *a, **k):
        if symbol == "ETH/USD":
            sig = Signal("ETH/USD", Side.BUY, "forced", "donchian_breakout", 9.0)
            dec = Decision(NOW, "ETH/USD", RegimeName.TREND, "donchian_breakout", Action.BUY, "forced", "")
            reg = Regime(RegimeName.TREND, "forced", 30, False, 0.01, False, False, "")
            return StrategyResult(sig, dec, reg)
        return evaluate(symbol, *a, **k)

    def force_allow(**kwargs):
        from agent1.types import RiskVerdict

        return RiskVerdict(True, "forced allow", 250.0, CapitalMode.NORMAL)

    monkeypatch.setattr("agent1.clock.strategy_engine.evaluate", fake_eval)
    monkeypatch.setattr("agent1.clock.can_enter", force_allow)
    loop = AgentLoop(tmp_cfg, feed, broker, store, rec, Notifier(tmp_path / "a.txt"), now_fn=lambda: NOW)
    broker.set_cash(5000)
    broker.replace_positions(())
    trace = loop.step()
    assert not any(e.symbol == "ETH/USD" for e in trace.entries)
    skips = [d for d in trace.decisions if d.symbol == "ETH/USD" and d.action == Action.SKIP]
    assert skips, "missing mark after can_enter must be an explicit SKIP, not a silent continue"
    assert any("open" in d.reason.lower() or "mark" in d.reason.lower() for d in skips)


def test_heartbeat_not_stamped_on_empty_snapshot(tmp_cfg, tmp_path):
    stale = datetime(2026, 1, 1, tzinfo=timezone.utc)
    stamp_heartbeat(tmp_cfg.heartbeat_path(), stale)
    empty = MarketSnapshot(marks={}, books={}, funding=(), btc_4h_bars=(), bars={}, bars_4h={}, as_of=NOW)
    assert snapshot_is_live(empty) is False
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    broker = PaperBroker(tmp_cfg, cash=5000)
    feed = FakeFeed(empty, frozenset(), ("BTC/USD",), ())
    loop = AgentLoop(tmp_cfg, feed, broker, store, rec, Notifier(tmp_path / "a.txt"), now_fn=lambda: NOW)
    broker.set_cash(5000)
    loop.step()
    hb = read_heartbeat(tmp_cfg.heartbeat_path())
    assert hb is not None
    # Empty tape is not live. Do not stamp. PROCESS STALE must still fire.
    assert hb.ts == stale


