from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from agent1.broker.paper import PaperBroker
from agent1.clock import AgentLoop
from agent1.journal import Journal
from agent1.lock import ProcessLock
from agent1.market.feed import FakeFeed
from agent1.notify import Notifier
from agent1.persist import DurableRecorder
from agent1.store.sqlite import Store
from agent1.strategy.engine import evaluate
from agent1.types import (
    Action,
    Bar,
    Book,
    Decision,
    Funding,
    Mark,
    MarketSnapshot,
    OrderIntent,
    Position,
    Regime,
    RegimeName,
    Side,
    Signal,
    StrategyResult,
)
from tests.conftest import make_bars, rising


def _sma200_under(symbol="ETH/USD"):
    return make_bars([200.0] * 209 + [50.0], symbol=symbol, tf="1d")


def _snap(now, marks, books=None, bars=None, btc=None):
    btc_1h = btc or make_bars(rising(30, 100, 0.1), symbol="BTC/USD")
    btc_4h = make_bars(rising(60, 100, 0.2), symbol="BTC/USD", tf="4h")
    return MarketSnapshot(
        marks=marks,
        books=books or {},
        funding=(),
        btc_4h_bars=btc_4h,
        bars=bars or {"BTC/USD": btc_1h},
        bars_4h={"BTC/USD": btc_4h},
        as_of=now,
    )


def test_csv_export_does_not_rewrite_the_book_every_scan(tmp_cfg, tmp_path):
    """CSV and the archive are derived views. Dumping every table once a minute
    is a full-database write that only gets slower as the book grows. A fill
    refreshes them at once; otherwise they run on a timer.
    """
    from agent1.clock import EXPORT_EVERY_S

    clock = [datetime(2026, 6, 1, 15, tzinfo=timezone.utc)]
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    broker = PaperBroker(tmp_cfg, cash=4000)
    marks = {"BTC/USD": Mark("BTC/USD", 110.0, ("kraken", "coinbase"), clock[0])}
    feed = FakeFeed(_snap(clock[0], marks), top=("BTC/USD",))
    loop = AgentLoop(
        tmp_cfg, feed, broker, store, rec,
        Notifier(tmp_path / "a.txt"),
        now_fn=lambda: clock[0],
    )
    dumps: list[object] = []
    store.export_csv = lambda dest: dumps.append(dest)
    store.write_decision_archive = lambda path: (0, 0)

    loop.step()
    assert len(dumps) == 1
    loop.step()
    assert len(dumps) == 1, "a quiet scan must not rewrite every table"
    clock[0] = clock[0] + timedelta(seconds=EXPORT_EVERY_S + 1)
    loop.step()
    assert len(dumps) == 2


def test_sma200_flatten_evaluated_before_any_new_buy(tmp_cfg, tmp_path, monkeypatch):
    now = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    broker = PaperBroker(tmp_cfg, cash=4000)
    pos = Position(
        "ETH/USD",
        Side.BUY,
        1.0,
        100.0,
        now, high_water=100.0,
        strategy="sma_trend",
    )
    broker.replace_positions((pos,))
    marks = {
        "ETH/USD": Mark("ETH/USD", 94.0, ("kraken", "coinbase"), now),
        "SOL/USD": Mark("SOL/USD", 20.0, ("kraken", "coinbase"), now),
        "BTC/USD": Mark("BTC/USD", 110.0, ("kraken", "coinbase"), now),
    }
    books = {"ETH/USD": Book("ETH/USD", "kraken", 93.5, 94.2, now)}
    bars = {
        "ETH/USD": _sma200_under("ETH/USD"),
        "SOL/USD": make_bars(rising(30, 19, 0.05), symbol="SOL/USD"),
        "BTC/USD": make_bars(rising(30, 100, 0.1), symbol="BTC/USD"),
    }
    snap = _snap(now, marks, books, bars)
    feed = FakeFeed(snap, kraken_spots=frozenset(marks), top=tuple(marks), alive=("kraken",))

    def fake_eval(symbol, *a, **k):
        if symbol == "SOL/USD":
            sig = Signal("SOL/USD", Side.BUY, "forced", "sma_trend", 9.0)
            dec = Decision(now, "SOL/USD", RegimeName.TREND, "sma_trend", Action.BUY, "forced", "")
            reg = Regime(RegimeName.TREND, "forced", 30, False, 0.01, False, False, "")
            return StrategyResult(sig, dec, reg)
        return evaluate(symbol, *a, **k)

    monkeypatch.setattr("agent1.clock.strategy_engine.evaluate", fake_eval)
    loop = AgentLoop(tmp_cfg, feed, broker, store, rec, Notifier(tmp_path / "a.txt"), now_fn=lambda: now)
    # Restore cash after ctor may have loaded empty store
    broker.set_cash(4000)
    broker.replace_positions((pos,))
    trace = loop.step()
    assert trace.phases.index("risk_exits") < trace.phases.index("ranked_buys")
    assert any(f.symbol == "ETH/USD" and f.side == Side.SELL for f in trace.exits)
    # SMA200 flatten ran; a later buy (if any) is after that phase
    if trace.entries:
        assert all(e.symbol != "ETH/USD" or e.side == Side.BUY for e in trace.entries)



def test_flatten_then_same_closed_bar_does_not_rebuy(tmp_cfg, tmp_path, monkeypatch):
    """SMA200 flatten on bar T, expire the lock, last closed bar still T — must not rebuy."""
    now = datetime(2026, 6, 1, 15, 30, tzinfo=timezone.utc)
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    broker = PaperBroker(tmp_cfg, cash=4000)
    pos = Position(
        "ETH/USD",
        Side.BUY,
        1.0,
        100.0,
        now, high_water=100.0,
        strategy="sma_trend",
    )
    marks = {
        "ETH/USD": Mark("ETH/USD", 94.0, ("kraken", "coinbase"), now),
        "BTC/USD": Mark("BTC/USD", 110.0, ("kraken", "coinbase"), now),
    }
    books = {"ETH/USD": Book("ETH/USD", "kraken", 93.5, 94.2, now)}
    eth_bars = _sma200_under("ETH/USD")
    bars = {
        "ETH/USD": eth_bars,
        "BTC/USD": make_bars(rising(30, 100, 0.1), symbol="BTC/USD"),
    }
    snap = _snap(now, marks, books, bars)
    feed = FakeFeed(snap, kraken_spots=frozenset(marks), top=tuple(marks), alive=("kraken",))

    def fake_eval(symbol, *a, **k):
        if symbol == "ETH/USD":
            sig = Signal("ETH/USD", Side.BUY, "forced", "sma_trend", 9.0)
            dec = Decision(now, "ETH/USD", RegimeName.TREND, "sma_trend", Action.BUY, "forced", "")
            reg = Regime(RegimeName.TREND, "forced", 30, False, 0.01, False, False, "")
            return StrategyResult(sig, dec, reg)
        return evaluate(symbol, *a, **k)

    monkeypatch.setattr("agent1.clock.strategy_engine.evaluate", fake_eval)
    loop = AgentLoop(tmp_cfg, feed, broker, store, rec, Notifier(tmp_path / "a.txt"), now_fn=lambda: now)
    broker.set_cash(4000)
    broker.replace_positions((pos,))
    t1 = loop.step()
    assert any(f.symbol == "ETH/USD" and f.side == Side.SELL for f in t1.exits)
    # Lock expired; last closed bar is still T. Would rebuy before candle-key-on-eval.
    loop._locks = []
    broker.set_cash(4000)
    t2 = loop.step()
    assert not any(e.symbol == "ETH/USD" for e in t2.entries)


def test_strategy_sell_through_halt_line_blocks_new_buys(tmp_cfg, tmp_path, monkeypatch):
    """A strategy sell that drops flatten through 8% must halt and buy nothing that step."""
    from agent1.types import DayState, ExitReason

    now = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    broker = PaperBroker(tmp_cfg, cash=1000)
    pos = Position(
        "ETH/USD",
        Side.BUY,
        40.0,
        100.0,
        now, high_water=100.0,
        strategy="mean_reversion",
    )
    # SOD start is $5000. Flatten-now uses the bid (50), so the dump is visible
    # before the ticket — same price the sell will get. Halt must still fire and
    # block the forced SOL buy. (Old mid-flatten hid this until the fill.)
    marks = {
        "ETH/USD": Mark("ETH/USD", 100.0, ("kraken", "coinbase"), now),
        "SOL/USD": Mark("SOL/USD", 20.0, ("kraken", "coinbase"), now),
        "BTC/USD": Mark("BTC/USD", 110.0, ("kraken", "coinbase"), now),
    }
    books = {
        "ETH/USD": Book("ETH/USD", "kraken", 50.0, 150.0, now),
        "SOL/USD": Book("SOL/USD", "kraken", 19.9, 20.1, now),
    }
    bars = {
        "ETH/USD": make_bars(rising(30, 90, 0.1), symbol="ETH/USD"),
        "SOL/USD": make_bars(rising(30, 19, 0.05), symbol="SOL/USD"),
        "BTC/USD": make_bars(rising(30, 100, 0.1), symbol="BTC/USD"),
    }
    snap = _snap(now, marks, books, bars)
    feed = FakeFeed(snap, kraken_spots=frozenset(marks), top=tuple(marks), alive=("kraken",))

    def fake_check(pos, mark, now_, bars_, cfg, book=None):
        if pos.symbol == "ETH/USD":
            return ExitReason(True, "Donchian: close under prior 10-bar low")
        return ExitReason(False, "hold")

    def fake_eval(symbol, *a, **k):
        if symbol == "SOL/USD":
            sig = Signal("SOL/USD", Side.BUY, "forced", "sma_trend", 9.0)
            dec = Decision(now, "SOL/USD", RegimeName.TREND, "sma_trend", Action.BUY, "forced", "")
            reg = Regime(RegimeName.TREND, "forced", 30, False, 0.01, False, False, "")
            return StrategyResult(sig, dec, reg)
        return evaluate(symbol, *a, **k)

    monkeypatch.setattr("agent1.clock.check_exit", fake_check)
    monkeypatch.setattr("agent1.clock.strategy_engine.evaluate", fake_eval)
    loop = AgentLoop(tmp_cfg, feed, broker, store, rec, Notifier(tmp_path / "a.txt"), now_fn=lambda: now)
    broker.set_cash(1000)
    broker.replace_positions((pos,))
    loop._day = DayState(
        utc_date="2026-06-01",
        start_equity=5000.0,
        halted=False,
        trades_today=0,
        yesterday_lost=False,
        day_pnl=0.0,
    )
    trace = loop.step()
    assert any(f.symbol == "ETH/USD" and f.side == Side.SELL for f in trace.exits)
    assert trace.halted is True
    assert trace.entries == ()
    assert "halt_recheck_after_sells" in trace.phases
    assert trace.phases.index("signal_sells") < trace.phases.index("halt_recheck_after_sells")
    assert trace.phases.index("halt_recheck_after_sells") < trace.phases.index("ranked_buys")



def test_persist_error_rolls_broker_cash_back(tmp_cfg, tmp_path, monkeypatch):
    from agent1.errors import PersistError

    now = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    broker = PaperBroker(tmp_cfg, cash=5000)
    marks = {
        "SOL/USD": Mark("SOL/USD", 20.0, ("kraken", "coinbase"), now),
        "BTC/USD": Mark("BTC/USD", 110.0, ("kraken", "coinbase"), now),
    }
    books = {"SOL/USD": Book("SOL/USD", "kraken", 19.9, 20.1, now)}
    bars = {
        "SOL/USD": make_bars(rising(30, 19, 0.05), symbol="SOL/USD"),
        "BTC/USD": make_bars(rising(30, 100, 0.1), symbol="BTC/USD"),
    }
    snap = _snap(now, marks, books, bars)
    feed = FakeFeed(snap, kraken_spots=frozenset(marks), top=tuple(marks), alive=("kraken",))

    def fake_eval(symbol, *a, **k):
        if symbol == "SOL/USD":
            sig = Signal("SOL/USD", Side.BUY, "forced", "sma_trend", 9.0)
            dec = Decision(now, "SOL/USD", RegimeName.TREND, "sma_trend", Action.BUY, "forced", "")
            reg = Regime(RegimeName.TREND, "forced", 30, False, 0.01, False, False, "")
            return StrategyResult(sig, dec, reg)
        return evaluate(symbol, *a, **k)

    monkeypatch.setattr("agent1.clock.strategy_engine.evaluate", fake_eval)

    def boom(tick):
        raise PersistError("boom")

    loop = AgentLoop(tmp_cfg, feed, broker, store, rec, Notifier(tmp_path / "a.txt"), now_fn=lambda: now)
    broker.set_cash(5000)
    broker.replace_positions(())
    cash_before = broker.cash()
    monkeypatch.setattr(store, "write_tick", boom)
    with pytest.raises(PersistError):
        loop.step()
    assert broker.cash() == cash_before
    assert broker.positions() == ()


def test_live_persist_error_does_not_rewind_a_fill(tmp_cfg, tmp_path, monkeypatch):
    from dataclasses import replace as dc_replace

    from agent1.errors import PersistError

    now = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    cfg = dc_replace(tmp_cfg, mode="live")
    broker = PaperBroker(cfg, cash=5000)
    marks = {
        "SOL/USD": Mark("SOL/USD", 20.0, ("kraken", "coinbase"), now),
        "BTC/USD": Mark("BTC/USD", 110.0, ("kraken", "coinbase"), now),
    }
    books = {"SOL/USD": Book("SOL/USD", "kraken", 19.9, 20.1, now)}
    bars = {
        "SOL/USD": make_bars(rising(30, 19, 0.05), symbol="SOL/USD"),
        "BTC/USD": make_bars(rising(30, 100, 0.1), symbol="BTC/USD"),
    }
    snap = _snap(now, marks, books, bars)
    feed = FakeFeed(snap, kraken_spots=frozenset(marks), top=tuple(marks), alive=("kraken",))

    def fake_eval(symbol, *a, **k):
        if symbol == "SOL/USD":
            sig = Signal("SOL/USD", Side.BUY, "forced", "sma_trend", 9.0)
            dec = Decision(now, "SOL/USD", RegimeName.TREND, "sma_trend", Action.BUY, "forced", "")
            reg = Regime(RegimeName.TREND, "forced", 30, False, 0.01, False, False, "")
            return StrategyResult(sig, dec, reg)
        return evaluate(symbol, *a, **k)

    monkeypatch.setattr("agent1.clock.strategy_engine.evaluate", fake_eval)

    def force_buy(
        snapshot, universe, day, capital, flat, now, jailed=frozenset(), btc_reg=None
    ):
        intent = OrderIntent("SOL/USD", Side.BUY, 1.0, "forced", "sma_trend")
        fill = broker.execute(intent, books["SOL/USD"], marks["SOL/USD"], now, None)
        return [fill], [], []

    def boom(tick):
        raise PersistError("boom")

    loop = AgentLoop(cfg, feed, broker, store, rec, Notifier(tmp_path / "a.txt"), now_fn=lambda: now)
    broker.set_cash(5000)
    broker.replace_positions(())
    monkeypatch.setattr(loop, "_ranked_buys", force_buy)
    monkeypatch.setattr(store, "write_tick", boom)
    with pytest.raises(PersistError):
        loop.step()
    assert broker.positions()
    alerts = (tmp_path / "a.txt").read_text(encoding="utf-8")
    assert "not rewound" in alerts


def test_seated_missing_mark_does_not_abort(tmp_cfg, tmp_path):
    """Unmarked seat: notify, omit from flatten, still stamp a live tape."""
    from agent1.heartbeat import read_heartbeat, stamp_heartbeat

    now = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)
    stale = datetime(2026, 1, 1, tzinfo=timezone.utc)
    stamp_heartbeat(tmp_cfg.heartbeat_path(), stale)
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    broker = PaperBroker(tmp_cfg, cash=4000)
    pos = Position(
        "ETH/USD",
        Side.BUY,
        1.0,
        100.0,
        now, high_water=100.0,
        strategy="sma_trend",
    )
    marks = {"BTC/USD": Mark("BTC/USD", 110.0, ("kraken", "coinbase"), now)}
    bars = {"BTC/USD": make_bars(rising(30, 100, 0.1), symbol="BTC/USD")}
    snap = _snap(now, marks, {}, bars)
    feed = FakeFeed(snap, kraken_spots=frozenset(marks), top=tuple(marks), alive=("kraken",))
    loop = AgentLoop(tmp_cfg, feed, broker, store, rec, Notifier(tmp_path / "a.txt"), now_fn=lambda: now)
    broker.set_cash(4000)
    broker.replace_positions((pos,))
    trace = loop.step()
    assert trace is not None
    assert "ETH/USD" in trace.omitted_marks
    assert broker.positions()  # still seated — no mark, no ghost sell
    hb = read_heartbeat(tmp_cfg.heartbeat_path())
    assert hb is not None
    assert hb.ts > stale


def test_forming_daily_bar_does_not_sell_a_seat(tmp_cfg, tmp_path):
    now = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    broker = PaperBroker(tmp_cfg, cash=4000)
    pos = Position(
        "ETH/USD",
        Side.BUY,
        1.0,
        100.0,
        now, high_water=100.0,
        strategy="donchian_breakout",
    )
    hold = make_bars([100.0] * 16, symbol="ETH/USD", tf="1d")
    dump = replace(
        hold[-1],
        close=50.0,
        low=50.0,
        closed=False,
        open_time=hold[-1].close_time,
        close_time=hold[-1].close_time + timedelta(days=1),
    )
    marks = {
        "ETH/USD": Mark("ETH/USD", 50.0, ("kraken", "coinbase"), now),
        "BTC/USD": Mark("BTC/USD", 110.0, ("kraken", "coinbase"), now),
    }
    books = {"ETH/USD": Book("ETH/USD", "kraken", 49.0, 51.0, now)}
    bars = {
        "ETH/USD": hold[:-1] + (dump,),
        "BTC/USD": make_bars(rising(30, 100, 0.1), symbol="BTC/USD"),
    }
    snap = _snap(now, marks, books, bars)
    feed = FakeFeed(snap, kraken_spots=frozenset(marks), top=tuple(marks), alive=("kraken",))
    loop = AgentLoop(tmp_cfg, feed, broker, store, rec, Notifier(tmp_path / "a.txt"), now_fn=lambda: now)
    broker.set_cash(4000)
    broker.replace_positions((pos,))
    trace = loop.step()
    assert not trace.exits
    seated = [p.symbol for p in broker.positions()]
    assert "ETH/USD" in seated


def test_ask_sizing_does_not_eat_reserve(tmp_cfg, tmp_path, monkeypatch):
    """cash = reserve + 250, ask 1% over mid. After execute leftover cash >= reserve."""
    now = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    reserve = tmp_cfg.account.starting_equity * tmp_cfg.account.cash_reserve_pct
    cash = reserve + 250.0
    broker = PaperBroker(tmp_cfg, cash=cash)
    mid = 100.0
    need = tmp_cfg.account.starting_equity - cash
    qty = need / (mid * (1.0 - tmp_cfg.slip_rate()) * (1.0 - tmp_cfg.fee_rate()))
    eth = Position(
        "ETH/USD",
        Side.BUY,
        qty,
        100.0,
        now, high_water=100.0,
        strategy="sma_trend",
    )
    marks = {
        "ETH/USD": Mark("ETH/USD", 100.0, ("kraken", "coinbase"), now),
        "SOL/USD": Mark("SOL/USD", 100.0, ("kraken", "coinbase"), now),
        "BTC/USD": Mark("BTC/USD", 110.0, ("kraken", "coinbase"), now),
    }
    books = {
        "ETH/USD": Book("ETH/USD", "kraken", 99.80, 100.20, now),
        "SOL/USD": Book("SOL/USD", "kraken", 99.80, 100.20, now),
    }
    bars = {
        "ETH/USD": make_bars(rising(30, 90, 0.1), symbol="ETH/USD"),
        "SOL/USD": make_bars(rising(30, 90, 0.1), symbol="SOL/USD"),
        "BTC/USD": make_bars(rising(30, 100, 0.1), symbol="BTC/USD"),
    }
    snap = _snap(now, marks, books, bars)
    feed = FakeFeed(snap, kraken_spots=frozenset(marks), top=tuple(marks), alive=("kraken",))

    def fake_eval(symbol, *a, **k):
        if symbol == "ETH/USD":
            sig = Signal("ETH/USD", Side.BUY, "forced", "donchian_breakout", 9.0)
            dec = Decision(now, "ETH/USD", RegimeName.TREND, "donchian_breakout", Action.BUY, "forced", "")
            reg = Regime(RegimeName.TREND, "forced", 30, False, 0.01, False, False, "")
            return StrategyResult(sig, dec, reg)
        return evaluate(symbol, *a, **k)

    monkeypatch.setattr("agent1.clock.strategy_engine.evaluate", fake_eval)
    # Seated leftover is not ETH — ETH is the name we try to buy.
    btc_pos = Position(
        "BTC/USD", Side.BUY, 38.6, 110.0, now, high_water=110.0, strategy="sma_trend",
    )
    # Give ETH a next-open print so daily fill math runs.
    eth_bars = bars["ETH/USD"]
    last = eth_bars[-1]
    from datetime import timedelta as _td
    forming = last.__class__(
        symbol=last.symbol, timeframe=last.timeframe,
        open_time=last.close_time, close_time=last.close_time + _td(days=1),
        open=100.0, high=100.0, low=100.0, close=100.0, volume=1.0, closed=False,
    )
    bars["ETH/USD"] = eth_bars + (forming,)
    snap = _snap(now, marks, books, bars)
    feed = FakeFeed(snap, kraken_spots=frozenset(marks), top=tuple(marks), alive=("kraken",))
    loop = AgentLoop(tmp_cfg, feed, broker, store, rec, Notifier(tmp_path / "a.txt"), now_fn=lambda: now)
    broker.set_cash(cash)
    broker.replace_positions((btc_pos,))
    flat_before = broker.flatten_now(marks, books)
    reserved = flat_before.equity * tmp_cfg.account.cash_reserve_pct
    trace = loop.step()
    assert any(e.symbol == "ETH/USD" for e in trace.entries)
    assert broker.cash() >= reserved - 1e-9
    fill = next(e for e in trace.entries if e.symbol == "ETH/USD")
    # Old mid-sizing: qty = size/mid, cost = qty*ask*(1+fee) > size and leftover < reserve.
    assert fill.cost_basis_usd <= (flat_before.cash - reserved) + 1e-6



def test_eaten_sma200_hold_does_not_sell_or_journal_a_sale(tmp_cfg, tmp_path):
    """check_exit HOLD (sale eaten) — clock must not sell then journal."""
    now = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    broker = PaperBroker(tmp_cfg, cash=4000)
    fee = tmp_cfg.fee_rate()
    pos = Position(
        "ETH/USD",
        Side.BUY,
        1.0,
        100.0,
        now, high_water=100.25,
        strategy="donchian_breakout",
        entry_fee=100.0 * fee,
    )
    marks = {
        "ETH/USD": Mark("ETH/USD", 100.31, ("kraken", "coinbase"), now),
        "BTC/USD": Mark("BTC/USD", 110.0, ("kraken", "coinbase"), now),
    }
    books = {"ETH/USD": Book("ETH/USD", "kraken", 100.30, 100.32, now)}
    bars = {
        "ETH/USD": _sma200_under("ETH/USD"),
        "BTC/USD": make_bars(rising(30, 100, 0.1), symbol="BTC/USD"),
    }
    snap = _snap(now, marks, books, bars)
    feed = FakeFeed(snap, kraken_spots=frozenset(marks), top=tuple(marks), alive=("kraken",))
    loop = AgentLoop(tmp_cfg, feed, broker, store, rec, Notifier(tmp_path / "a.txt"), now_fn=lambda: now)
    broker.set_cash(4000)
    broker.replace_positions((pos,))
    trace = loop.step()
    assert not any(f.symbol == "ETH/USD" and f.side == Side.SELL for f in trace.exits)
    assert any(p.symbol == "ETH/USD" for p in broker.positions())
    journal = (tmp_path / "j.txt").read_text()
    assert "SELL" not in journal or "ETH/USD" not in journal or "SMA200" not in journal


def test_second_buy_on_same_closed_bar_skipped(tmp_cfg, tmp_path, monkeypatch):
    """Three TREND names on one 23:00 scan: only one fills; the rest is the rip skip."""
    now = datetime(2026, 6, 1, 23, 0, 52, tzinfo=timezone.utc)
    names = ("BTC/USD", "ETH/USD", "SOL/USD")
    marks = {n: Mark(n, 20.0, ("kraken", "coinbase"), now) for n in names}
    marks["BTC/USD"] = Mark("BTC/USD", 110.0, ("kraken", "coinbase"), now)
    books = {n: Book(n, "kraken", 19.99, 20.01, now) for n in names}
    bars = {n: make_bars(rising(30, 19, 0.05), symbol=n) for n in names}
    bars["BTC/USD"] = make_bars(rising(30, 100, 0.1), symbol="BTC/USD")
    from datetime import timedelta as _td
    for n, bb in list(bars.items()):
        last = bb[-1]
        bars[n] = bb + (last.__class__(
            symbol=n, timeframe=last.timeframe,
            open_time=last.close_time, close_time=last.close_time + _td(hours=1),
            open=20.0, high=20.0, low=20.0, close=20.0, volume=1.0, closed=False,
        ),)
    snap = _snap(now, marks, books, bars)
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    broker = PaperBroker(tmp_cfg, cash=5000)
    feed = FakeFeed(snap, kraken_spots=frozenset(marks), top=tuple(marks), alive=("kraken",))

    def fake_eval(symbol, *a, **k):
        if symbol in names:
            sig = Signal(symbol, Side.BUY, "forced", "sma_trend", 9.0)
            dec = Decision(now, symbol, RegimeName.TREND, "sma_trend", Action.BUY, "forced", "")
            reg = Regime(RegimeName.TREND, "forced", 30, False, 0.01, False, False, "")
            return StrategyResult(sig, dec, reg)
        return evaluate(symbol, *a, **k)

    monkeypatch.setattr("agent1.clock.strategy_engine.evaluate", fake_eval)
    loop = AgentLoop(tmp_cfg, feed, broker, store, rec, Notifier(tmp_path / "a.txt"), now_fn=lambda: now)
    broker.set_cash(5000)
    broker.replace_positions(())
    trace = loop.step()
    assert len(trace.entries) == 1
    assert trace.entries[0].symbol == "BTC/USD"
    assert not any(e.symbol in {"ETH/USD", "SOL/USD"} for e in trace.entries)

    # Same hour, a fourth name: prior paper fills in this bucket still count.
    extra = "DDD/USD"
    marks2 = dict(marks)
    marks2[extra] = Mark(extra, 20.0, ("kraken", "coinbase"), now)
    books2 = dict(books)
    books2[extra] = Book(extra, "kraken", 19.99, 20.01, now)
    bars2 = dict(bars)
    bars2[extra] = make_bars(rising(30, 19, 0.05), symbol=extra)
    snap2 = _snap(now, marks2, books2, bars2)
    feed.snapshot = snap2
    feed.kraken_spots = frozenset(marks2)
    feed.top = tuple(marks2)

    def fake_eval2(symbol, *a, **k):
        if symbol == extra:
            sig = Signal(symbol, Side.BUY, "forced", "sma_trend", 9.0)
            dec = Decision(now, symbol, RegimeName.TREND, "sma_trend", Action.BUY, "forced", "")
            reg = Regime(RegimeName.TREND, "forced", 30, False, 0.01, False, False, "")
            return StrategyResult(sig, dec, reg)
        return evaluate(symbol, *a, **k)

    monkeypatch.setattr("agent1.clock.strategy_engine.evaluate", fake_eval2)
    t2 = loop.step()
    assert not any(e.symbol == extra for e in t2.entries)


def test_loss_exit_journals_twelve_candle_lock(tmp_cfg, tmp_path):
    from datetime import timedelta
    now = datetime(2026, 6, 1, 15, 10, tzinfo=timezone.utc)
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    broker = PaperBroker(tmp_cfg, cash=4000)
    pos = Position(
        "ETH/USD",
        Side.BUY,
        1.0,
        100.0,
        now, high_water=100.0,
        strategy="sma_trend",
    )
    marks = {
        "ETH/USD": Mark("ETH/USD", 94.0, ("kraken", "coinbase"), now),
        "BTC/USD": Mark("BTC/USD", 110.0, ("kraken", "coinbase"), now),
    }
    books = {"ETH/USD": Book("ETH/USD", "kraken", 93.5, 94.2, now)}
    bars = {
        "ETH/USD": _sma200_under("ETH/USD"),
        "BTC/USD": make_bars(rising(30, 100, 0.1), symbol="BTC/USD"),
    }
    snap = _snap(now, marks, books, bars)
    feed = FakeFeed(snap, kraken_spots=frozenset(marks), top=tuple(marks), alive=("kraken",))
    loop = AgentLoop(tmp_cfg, feed, broker, store, rec, Notifier(tmp_path / "a.txt"), now_fn=lambda: now)
    broker.set_cash(4000)
    broker.replace_positions((pos,))
    trace = loop.step()
    assert any(f.symbol == "ETH/USD" and f.side == Side.SELL for f in trace.exits)
    from agent1.risk.engine import lock_after_exit
    eth_locks = [lk for lk in loop._locks if lk.symbol == "ETH/USD"]
    assert eth_locks
    signal_close = bars["ETH/USD"][-1].close_time
    expected = lock_after_exit(
        "ETH/USD", now, tmp_cfg, "SMA200 flatten", signal_close=signal_close, stop_or_loss=True
    )
    winner = lock_after_exit(
        "ETH/USD", now, tmp_cfg, "Donchian exit", signal_close=signal_close, stop_or_loss=False
    )
    assert eth_locks[0].until == expected.until
    assert eth_locks[0].until > winner.until
    assert (eth_locks[0].until - signal_close) >= timedelta(days=12)
    journal = (tmp_path / "j.txt").read_text(encoding="utf-8")
    until_s = eth_locks[0].until.astimezone(timezone.utc).isoformat()
    assert until_s in journal or until_s.replace("+00:00", "+00:00") in journal
    assert "until" in journal.lower()

