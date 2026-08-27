"""Sellability contract. Must fail on the old scan/can_enter behavior.

If we cannot sell it on Kraken, or there is no bid, we do not buy it.
Scan may still watch an unlisted name for the jail and the tape. Fiat FX
is not crypto. Age is not a gate. Meme ticker names are not a filter.
"""

from __future__ import annotations

from datetime import datetime, timezone

from agent1.broker.paper import PaperBroker
from agent1.clock import AgentLoop
from agent1.journal import Journal
from agent1.lock import ProcessLock
from agent1.market.feed import FakeFeed
from agent1.market.universe import (
    REASON_NO_BID,
    REASON_NO_KRAKEN_BOOK,
    REASON_NOT_SELLABLE,
    book_refuse_reason,
    filter_universe,
    is_fiat_base,
    is_sellable_spot,
    usable_kraken_bid,
)
from agent1.notify import Notifier
from agent1.persist import DurableRecorder
from agent1.risk.engine import assess_capital, can_enter
from agent1.store.sqlite import Store
from agent1.types import (
    Book,
    FlattenNowEquity,
    Mark,
    MarketSnapshot,
    Position,
    RegimeName,
    Side,
    Signal,
)
from tests.conftest import make_bars, rising

NOW = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)
QUOTES = ("USD", "USDT", "USDC")


def _filter(symbols, kraken, *, require_kraken=True):
    return filter_universe(
        symbols,
        quotes=QUOTES,
        no_leveraged=True,
        kraken_listed=kraken,
        require_kraken=require_kraken,
    )


def _book(sym="BTC/USD", venue="kraken", bid=99.95, ask=100.05):
    return Book(sym, venue, bid, ask, NOW)


def _mark(sym="BTC/USD", mid=100.0):
    return Mark(sym, mid, ("kraken", "coinbase"), NOW)


def _sig(sym="BTC/USD"):
    return Signal(sym, Side.BUY, "test", "sma_trend", 1.0)


def _can_enter(tmp_cfg, **kwargs):
    from agent1.types import DayState

    flat = FlattenNowEquity(5000, 5000, (), True)
    cap = assess_capital(flat, 5000, False, tmp_cfg)
    symbol = kwargs.pop("symbol", "BTC/USD")
    book = kwargs.pop("book", None)
    kraken_listed = kwargs.pop("kraken_listed", True)
    mark = kwargs.pop("mark", _mark(symbol))
    return can_enter(
        signal=_sig(symbol),
        cfg=tmp_cfg,
        day=DayState("2026-06-01", 5000, False, 0, False, 0.0),
        capital=cap,
        flat=flat,
        positions=(),
        locks=(),
        now=NOW,
        btc_regime=RegimeName.TREND,
        kraken_listed=kraken_listed,
        entries_this_bar=0,
        open_seats=15,
        mark=mark,
        book=book,
        **kwargs,
    )


def test_fiat_fx_not_sellable_even_with_bars():
    """GBP/USD, EUR/USD, AUD/USD have bars on the live desk. They are not crypto we can sell."""
    fx = ("GBP/USD", "EUR/USD", "AUD/USD")
    for sym in fx:
        assert is_fiat_base(sym)
        assert not is_sellable_spot(sym)
    bars_names = (*fx, "BTC/USD", "ETH/USD")
    kraken = frozenset(bars_names)
    got = _filter(bars_names, kraken, require_kraken=True)
    for sym in fx:
        assert sym not in got
    assert "BTC/USD" in got
    assert "ETH/USD" in got


def test_kraken_unlisted_alt_dropped_when_require_kraken():
    """Old scan used require_kraken=False, so an unlisted alt still entered the journal."""
    symbols = ("BTC/USD", "FAKEALT/USD")
    kraken = frozenset({"BTC/USD"})
    got = _filter(symbols, kraken, require_kraken=True)
    assert "FAKEALT/USD" not in got
    assert "BTC/USD" in got
    # Same-base other allowed quote is still ok.
    got_usdt = _filter(("BTC/USDT",), frozenset({"BTC/USD"}), require_kraken=True)
    assert "BTC/USDT" in got_usdt


def test_leveraged_and_bad_quote_dropped():
    assert not is_sellable_spot("BTCUP/USD")
    assert not is_sellable_spot("ETH3L/USD")
    assert not is_sellable_spot("BTC/EUR")
    got = _filter(("BTCUP/USD", "ETH3L/USD", "BTC/EUR", "SOL/USD"), frozenset({"SOL/USD", "BTCUP/USD"}), require_kraken=True)
    assert got == ("SOL/USD",)


def test_meme_tickers_are_not_name_filtered():
    """PUMP / HYPE are not banned by word. Listing + book decide."""
    assert is_sellable_spot("PUMP/USD")
    assert is_sellable_spot("HYPE/USD")
    got = _filter(("PUMP/USD", "HYPE/USD"), frozenset({"PUMP/USD", "HYPE/USD"}), require_kraken=True)
    assert "PUMP/USD" in got
    assert "HYPE/USD" in got


def test_scan_drops_fx_watches_unlisted_keeps_seated(tmp_cfg, tmp_path):
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    broker = PaperBroker(tmp_cfg, cash=5000)
    seated_dead = Position("DELISTED/USD", Side.BUY, 1.0, 10.0, NOW, 10.0, "sma_trend",
    )
    broker.replace_positions((seated_dead,))
    marks = {
        "BTC/USD": _mark("BTC/USD"),
        "GBP/USD": _mark("GBP/USD", 1.27),
        "EUR/USD": _mark("EUR/USD", 1.08),
        "AUD/USD": _mark("AUD/USD", 0.66),
        "FAKEALT/USD": _mark("FAKEALT/USD", 2.0),
        "NEW/USD": _mark("NEW/USD", 0.4),
        "DELISTED/USD": _mark("DELISTED/USD", 10.0),
    }
    bars = {sym: make_bars(rising(3, 10, 0.01), symbol=sym) for sym in marks}
    snap = MarketSnapshot(marks, {}, (), (), bars, {}, NOW)
    kraken = frozenset({"BTC/USD", "NEW/USD"})  # FX and FAKEALT and DELISTED are not listed
    feed = FakeFeed(snap, kraken_spots=kraken, top=tuple(marks), alive=("kraken",))
    loop = AgentLoop(tmp_cfg, feed, broker, store, rec, Notifier(tmp_path / "a.txt"), now_fn=lambda: NOW)
    broker.replace_positions((seated_dead,))
    uni = loop._scan_universe(snap)
    assert "GBP/USD" not in uni
    assert "EUR/USD" not in uni
    assert "AUD/USD" not in uni
    # Unlisted still watched (jail / multi-venue tape). Kraken remains the buy door.
    assert "FAKEALT/USD" in uni
    assert "BTC/USD" in uni
    # Age is not a gate. A Kraken-listed new name stays in the 1h scan.
    assert "NEW/USD" in uni
    # Seated stays even if Kraken no longer lists it (we must still be able to exit).
    assert "DELISTED/USD" in uni


def test_can_enter_refuses_no_book(tmp_cfg):
    v = _can_enter(tmp_cfg, symbol="BTC/USD", book=None, kraken_listed=True)
    assert not v.allowed
    assert v.reason == REASON_NO_BID


def test_can_enter_refuses_bid_le_zero(tmp_cfg):
    v = _can_enter(tmp_cfg, symbol="BTC/USD", book=_book("BTC/USD", bid=0.0, ask=101.0), kraken_listed=True)
    assert not v.allowed
    assert v.reason == REASON_NO_BID
    crossed = _can_enter(tmp_cfg, symbol="BTC/USD", book=_book("BTC/USD", bid=102.0, ask=101.0), kraken_listed=True)
    assert not crossed.allowed
    assert crossed.reason == REASON_NO_BID


def test_can_enter_refuses_coinbase_only_book(tmp_cfg):
    """A Coinbase-only book is not 'we can sell it on Kraken.'"""
    cb = _book("BTC/USD", venue="coinbase", bid=99.0, ask=101.0)
    v = _can_enter(tmp_cfg, symbol="BTC/USD", book=cb, kraken_listed=True)
    assert not v.allowed
    assert v.reason == REASON_NO_KRAKEN_BOOK
    assert book_refuse_reason(cb) == REASON_NO_KRAKEN_BOOK
    assert not usable_kraken_bid(cb)


def test_can_enter_refuses_fiat_even_if_kraken_listed_and_booked(tmp_cfg):
    book = _book("GBP/USD", bid=1.26, ask=1.27)
    v = _can_enter(tmp_cfg, symbol="GBP/USD", book=book, kraken_listed=True, mark=_mark("GBP/USD", 1.265))
    assert not v.allowed
    assert v.reason == REASON_NOT_SELLABLE


def test_btc_with_kraken_bid_passes_sellable_and_can_enter(tmp_cfg):
    book = _book("BTC/USD", bid=99.95, ask=100.05)
    assert is_sellable_spot("BTC/USD")
    assert usable_kraken_bid(book)
    assert book_refuse_reason(book) is None
    v = _can_enter(tmp_cfg, symbol="BTC/USD", book=book, kraken_listed=True)
    assert v.allowed, v.reason


def test_new_coin_few_bars_with_kraken_bid_passes_sellable(tmp_cfg):
    """Early entries are wanted. Few bars + live Kraken bid = sellable check passes."""
    book = _book("NEW/USD", bid=0.3995, ask=0.4005)
    assert is_sellable_spot("NEW/USD")
    assert book_refuse_reason(book) is None
    v = _can_enter(tmp_cfg, symbol="NEW/USD", book=book, kraken_listed=True, mark=_mark("NEW/USD", 0.4))
    assert v.allowed, v.reason


def test_can_enter_refuses_wide_spread(tmp_cfg):
    """A 2% book plus 1.6% taker is a fee mill. Tight books still enter."""
    wide = _book("BTC/USD", bid=99.0, ask=101.0)
    v = _can_enter(tmp_cfg, symbol="BTC/USD", book=wide, kraken_listed=True)
    assert not v.allowed
    assert "fee mill" in v.reason
    tight = _book("BTC/USD", bid=99.95, ask=100.05)
    ok = _can_enter(tmp_cfg, symbol="BTC/USD", book=tight, kraken_listed=True)
    assert ok.allowed, ok.reason


def test_new_coin_few_bars_without_kraken_bid_refused(tmp_cfg):
    """Hype tape with no Kraken bid = cannot sell later = no seat."""
    v = _can_enter(tmp_cfg, symbol="NEW/USD", book=None, kraken_listed=True, mark=_mark("NEW/USD", 0.4))
    assert not v.allowed
    assert v.reason == REASON_NO_BID
    listed_but_cb = _can_enter(
        tmp_cfg,
        symbol="NEW/USD",
        book=_book("NEW/USD", venue="coinbase", bid=0.39, ask=0.41),
        kraken_listed=True,
        mark=_mark("NEW/USD", 0.4),
    )
    assert not listed_but_cb.allowed
    assert listed_but_cb.reason == REASON_NO_KRAKEN_BOOK


def test_usd_peg_base_not_sellable():
    """USDT/USD and USDC/USDT are pegs. A peg cannot pay the fee. Quote-stable is fine."""
    assert not is_sellable_spot("USDT/USD")
    assert not is_sellable_spot("USDC/USD")
    assert not is_sellable_spot("USDC/USDT")
    assert is_sellable_spot("BTC/USDT")  # quote stable is fine
    assert is_sellable_spot("PAXG/USD")  # gold is not a peg
    pegs = ("USDT/USD", "USDC/USD", "USDC/USDT")
    got = _filter((*pegs, "BTC/USDT", "PAXG/USD"), frozenset({*pegs, "BTC/USDT", "PAXG/USD"}))
    for sym in pegs:
        assert sym not in got
    assert "BTC/USDT" in got
    assert "PAXG/USD" in got

