from datetime import datetime, timedelta, timezone

from agent1.clock import AgentLoop
from agent1.broker.paper import PaperBroker
from agent1.journal import Journal
from agent1.lock import ProcessLock
from agent1.market.candles import CandleCache, last_closed_open
from agent1.market.feed import FakeFeed
from agent1.notify import Notifier
from agent1.persist import DurableRecorder
from agent1.store.sqlite import Store
from agent1.types import Action, Book, Decision, Mark, MarketSnapshot, Regime, RegimeName, Side, Signal, StrategyResult
from tests.conftest import make_bars, rising


def test_skip_rest_while_same_candle():
    cache = CandleCache()
    now = datetime(2026, 6, 1, 15, 10, tzinfo=timezone.utc)
    assert cache.should_fetch("ETH/USD", "1h", now)
    cache.mark_fetched("ETH/USD", "1h", last_closed_open(now, "1h"))
    later = now + timedelta(minutes=20)
    assert cache.should_fetch("ETH/USD", "1h", later) is False


def test_evict_on_time_jump():
    cache = CandleCache()
    now = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)
    cache.should_fetch("ETH/USD", "1h", now)
    cache.mark_fetched("ETH/USD", "1h", last_closed_open(now, "1h"))
    jumped = now + timedelta(hours=10)
    assert cache.should_fetch("ETH/USD", "1h", jumped) is True


def test_same_closed_bar_not_traded_twice(tmp_cfg, tmp_path, monkeypatch):
    now = datetime(2026, 6, 1, 16, tzinfo=timezone.utc)
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    broker = PaperBroker(tmp_cfg, cash=5000)
    btc = make_bars(rising(30, 100, 0.1), symbol="BTC/USD")
    forming = btc[-1].__class__(
        symbol="BTC/USD",
        timeframe=btc[-1].timeframe,
        open_time=btc[-1].close_time,
        close_time=btc[-1].close_time + (btc[-1].close_time - btc[-1].open_time),
        open=111.11,
        high=111.11,
        low=111.11,
        close=111.11,
        volume=1.0,
        closed=False,
    )
    marks = {
        "BTC/USD": Mark("BTC/USD", 110.0, ("kraken", "coinbase"), now),
        "ETH/USD": Mark("ETH/USD", 20.0, ("kraken", "coinbase"), now),
    }
    bars = {"BTC/USD": btc + (forming,), "ETH/USD": make_bars(rising(30, 19, 0.05), symbol="ETH/USD")}
    btc_4h = make_bars(rising(60, 100, 0.2), symbol="BTC/USD", tf="4h")
    books = {"BTC/USD": Book("BTC/USD", "kraken", 109.9, 110.1, now)}
    snap = MarketSnapshot(marks, books, (), btc_4h, bars, {"BTC/USD": btc_4h}, now)
    feed = FakeFeed(snap, frozenset(marks), tuple(marks), ("kraken",))

    def fake_eval(symbol, *a, **k):
        if symbol == "BTC/USD":
            sig = Signal("BTC/USD", Side.BUY, "forced", "donchian_breakout", 9.0)
            dec = Decision(now, "BTC/USD", RegimeName.TREND, "donchian_breakout", Action.BUY, "forced", "")
            return StrategyResult(sig, dec, Regime(RegimeName.TREND, "x", 30, False, 0.01, False, False, ""))
        return StrategyResult(
            Signal(symbol, None, "skip", "none", 0),
            Decision(now, symbol, RegimeName.TREND, "none", Action.SKIP, "skip", ""),
            Regime(RegimeName.TREND, "x", 30, False, 0.01, False, False, ""),
        )

    monkeypatch.setattr("agent1.clock.strategy_engine.evaluate", fake_eval)
    loop = AgentLoop(tmp_cfg, feed, broker, store, rec, Notifier(tmp_path / "a.txt"), now_fn=lambda: now)
    broker.set_cash(5000)
    t1 = loop.step()
    assert any(e.symbol == "BTC/USD" for e in t1.entries)
    broker.replace_positions(())
    broker.set_cash(5000)
    t2 = loop.step()
    assert not any(e.symbol == "BTC/USD" for e in t2.entries)
