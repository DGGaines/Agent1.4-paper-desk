"""Kraken's book must stay on the tape. Tightest-wins used to let Coinbase overwrite it."""

from __future__ import annotations

from datetime import datetime, timezone

from agent1.market.feed import keep_listed_book
from agent1.market.universe import REASON_NO_KRAKEN_BOOK, book_refuse_reason, usable_kraken_bid
from agent1.types import Book
from tests.test_sellable import _can_enter

NOW = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)


def _kraken():
    return Book("BTC/USD", "kraken", 99.80, 100.20, NOW)


def _coinbase():
    return Book("BTC/USD", "coinbase", 99.90, 100.10, NOW)


def test_kraken_then_tighter_coinbase_keeps_kraken():
    kept = keep_listed_book(_kraken(), _coinbase())
    assert kept.venue == "kraken"
    assert kept.bid == 99.80
    assert kept.ask == 100.20


def test_coinbase_then_kraken_ends_as_kraken():
    kept = keep_listed_book(_coinbase(), _kraken())
    assert kept.venue == "kraken"
    assert kept.bid == 99.80
    assert kept.ask == 100.20


def test_coinbase_only_remains_coinbase():
    kept = keep_listed_book(None, _coinbase())
    assert kept.venue == "coinbase"
    assert kept.bid == 99.90
    assert kept.ask == 100.10


def test_merged_kraken_then_tighter_coinbase_can_enter(tmp_cfg):
    merged = keep_listed_book(_kraken(), _coinbase())
    assert usable_kraken_bid(merged)
    assert book_refuse_reason(merged) is None
    v = _can_enter(tmp_cfg, symbol="BTC/USD", book=merged, kraken_listed=True)
    assert v.allowed, v.reason
    assert v.reason != REASON_NO_KRAKEN_BOOK


def test_pull_venue_kraken_not_replaced_by_tighter_coinbase(tmp_cfg):
    import threading

    import ccxt

    from agent1.market.feed import CcxtFeed, _SoftBan

    class Ven:
        def __init__(self, bid: float, ask: float) -> None:
            self._bid = bid
            self._ask = ask

        def fetch_tickers(self):
            return {"BTC/USD": {"bid": self._bid, "ask": self._ask, "last": (self._bid + self._ask) / 2.0}}

    feed = object.__new__(CcxtFeed)
    feed._cfg = tmp_cfg
    feed._venue_btc = {}
    feed._ccxt = ccxt
    feed._locks = {"kraken": threading.Lock(), "coinbase": threading.Lock()}
    feed._bans = {"kraken": _SoftBan(), "coinbase": _SoftBan()}
    quotes: dict = {}
    seen: dict = {}
    books: dict = {}
    funding: list = []
    needed = {"BTC/USD"}
    feed._pull_venue("kraken", Ven(99.0, 101.0), needed, NOW, quotes, seen, books, funding)
    feed._pull_venue("coinbase", Ven(99.5, 100.5), needed, NOW, quotes, seen, books, funding)
    book = books["BTC/USD"]
    assert book.venue == "kraken"
    assert book.bid == 99.0
    assert book.ask == 101.0
    feed._pull_venue("kraken", Ven(98.0, 102.0), needed, NOW, quotes, seen, books, funding)
    later = books["BTC/USD"]
    assert later.venue == "kraken"
    assert later.bid == 98.0
    assert later.ask == 102.0
