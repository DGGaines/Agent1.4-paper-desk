from datetime import datetime, timezone

from agent1.broker.paper import PaperBroker
from agent1.clock import AgentLoop
from agent1.journal import Journal
from agent1.lock import ProcessLock
from agent1.market.feed import FakeFeed
from agent1.notify import Notifier
from agent1.persist import DurableRecorder
from agent1.store.sqlite import Store
from agent1.types import Mark, MarketSnapshot
from tests.conftest import make_bars, rising


class RecordingFakeFeed(FakeFeed):
    """Stores the symbols argument. FakeFeed normally ignores it — that hid the old bug."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.requested: list[tuple[str, ...]] = []

    def fetch_snapshot(self, symbols: tuple[str, ...], now, pulse=None):
        self.requested.append(tuple(symbols))
        return super().fetch_snapshot(symbols, now, pulse=pulse)


def test_step_requests_universe_symbols_from_top(tmp_cfg, tmp_path):
    now = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    broker = PaperBroker(tmp_cfg, cash=5000)
    marks = {
        "BTC/USD": Mark("BTC/USD", 110.0, ("kraken",), now),
        "ETH/USD": Mark("ETH/USD", 20.0, ("kraken",), now),
        "SOL/USD": Mark("SOL/USD", 20.0, ("kraken",), now),
    }
    bars = {
        "BTC/USD": make_bars(rising(30, 100, 0.1), symbol="BTC/USD"),
        "ETH/USD": make_bars(rising(30, 19, 0.05), symbol="ETH/USD"),
        "SOL/USD": make_bars(rising(30, 19, 0.05), symbol="SOL/USD"),
    }
    btc_4h = make_bars(rising(60, 100, 0.2), symbol="BTC/USD", tf="4h")
    snap = MarketSnapshot(marks, {}, (), btc_4h, bars, {"BTC/USD": btc_4h}, now)
    top = ("BTC/USD", "ETH/USD", "SOL/USD")
    feed = RecordingFakeFeed(snap, frozenset(marks), top, ("kraken",))
    loop = AgentLoop(tmp_cfg, feed, broker, store, rec, Notifier(tmp_path / "a.txt"), now_fn=lambda: now)
    broker.set_cash(5000)
    loop.step()
    requested = set()
    for batch in feed.requested:
        requested.update(batch)
    # 1h desk fetches seated + BTC/ETH + top-volume. SOL is in that top list.
    assert "SOL/USD" in requested
    assert any(s.startswith("BTC/") for s in requested)
    assert any(s.startswith("ETH/") for s in requested)


def test_missing_symbol_does_not_soft_ban(tmp_cfg):
    import threading

    import ccxt

    from agent1.market.candles import CandleCache
    from agent1.market.feed import CcxtFeed, _SoftBan, _is_missing_symbol, _soft_ban_hit

    assert _is_missing_symbol(ccxt.BadSymbol("no market"), ccxt) is True
    assert _soft_ban_hit(ccxt.BadSymbol("no market"), ccxt) is False
    assert _soft_ban_hit(ccxt.NetworkError("timeout"), ccxt) is True
    assert _soft_ban_hit(ccxt.ExchangeError("banned"), ccxt) is True

    feed = object.__new__(CcxtFeed)
    feed._cfg = tmp_cfg
    feed._ccxt = ccxt
    feed._locks = {"kraken": threading.Lock()}
    feed._bans = {"kraken": _SoftBan()}
    feed._candles = CandleCache()
    feed._bar_cache = {}
    feed._alive = set()
    feed._venue_btc = {}

    class Missing:
        def fetch_ohlcv(self, *a, **k):
            raise ccxt.BadSymbol("kraken does not have market symbol FAKE/USD")

    feed._ex = {"kraken": Missing()}
    now = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)
    feed._ohlcv("FAKE/USD", "1h", now)
    assert feed._bans["kraken"].failures == 0

    class Transport:
        def fetch_ohlcv(self, *a, **k):
            raise OSError("timed out")

    feed._ex = {"kraken": Transport()}
    feed._bar_cache = {}
    import pytest
    from agent1.errors import VenueIOError
    with pytest.raises(VenueIOError):
        feed._ohlcv("FAKE/USD", "1h", now)
    assert feed._bans["kraken"].failures == 1


def test_ccxt_like_feed_fetches_ohlcv_for_every_requested_symbol(tmp_cfg):
    """The live request path must actually pull OHLCV, not just ask the clock for SOL."""
    import threading

    import ccxt

    from agent1.market.candles import CandleCache
    from agent1.market.feed import CcxtFeed, _SoftBan

    recorded: list[tuple[str, str]] = []
    now = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)
    ms = int((now.timestamp() - 3600) * 1000)

    class Recorder:
        def fetch_tickers(self):
            return {
                "BTC/USD": {"bid": 100.0, "ask": 101.0, "last": 100.5},
                "ETH/USD": {"bid": 20.0, "ask": 21.0, "last": 20.5},
                "SOL/USD": {"bid": 10.0, "ask": 11.0, "last": 10.5},
            }

        def fetch_ohlcv(self, symbol, timeframe="1h", limit=100, **k):
            recorded.append((symbol, timeframe))
            return [[ms, 100.0, 101.0, 99.0, 100.5, 10.0]]

    feed = object.__new__(CcxtFeed)
    feed._cfg = tmp_cfg
    feed._ccxt = ccxt
    feed._locks = {"kraken": threading.Lock()}
    feed._bans = {"kraken": _SoftBan()}
    feed._candles = CandleCache()
    feed._bar_cache = {}
    feed._alive = set()
    feed._venue_btc = {}
    feed._top_cache = ()
    feed._ex = {"kraken": Recorder()}
    wanted = ("BTC/USD", "ETH/USD", "SOL/USD")
    snap = feed.fetch_snapshot(wanted, now)
    fetched = {sym for sym, _tf in recorded}
    for sym in wanted:
        assert sym in fetched, f"live path never fetched OHLCV for {sym}; got {fetched}"
    assert "SOL/USD" in snap.bars


def test_list_kraken_spots_refreshes_next_utc_day(tmp_cfg):
    import threading
    from types import SimpleNamespace

    from agent1.market.feed import CcxtFeed

    class Ex:
        def __init__(self) -> None:
            self.calls = 0
            self.markets = {
                "BTC/USD": {"spot": True, "active": True},
                "ETH/USD": {"spot": True, "active": True},
            }

        def load_markets(self):
            self.calls += 1
            return self.markets

    feed = object.__new__(CcxtFeed)
    feed._cfg = tmp_cfg
    feed._ex = {"kraken": Ex()}
    feed._locks = {"kraken": threading.Lock()}
    feed._ccxt = SimpleNamespace(BaseError=Exception)
    feed._kraken_spots = None
    feed._kraken_spots_on = None
    d0 = datetime(2026, 8, 20, 12, tzinfo=timezone.utc)
    d1 = datetime(2026, 8, 21, 0, 1, tzinfo=timezone.utc)
    first = feed.list_kraken_spots(d0)
    assert "BTC/USD" in first
    assert feed._ex["kraken"].calls == 1
    again = feed.list_kraken_spots(d0)
    assert again == first
    assert feed._ex["kraken"].calls == 1
    nxt = feed.list_kraken_spots(d1)
    assert feed._ex["kraken"].calls == 2
    assert "ETH/USD" in nxt


def test_rank_top_bases_hears_volume_off_kraken():
    from agent1.market.feed import rank_top_bases

    ranked = [
        (100.0, "AAA/USD"),
        (9000.0, "HOT/USDT"),
        (8000.0, "HOT/USD"),
        (200.0, "BTC/USD"),
    ]
    got = rank_top_bases(ranked, 10, ("USD", "USDT", "USDC"))
    assert got[0] == "HOT/USD"
    assert "AAA/USD" in got
    assert "BTC/USD" in got
