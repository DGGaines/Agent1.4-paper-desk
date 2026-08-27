"""Crypto jail. One unsellable scan is not a sentence."""

from datetime import datetime, timezone

from agent1.jail import classify, observe, view
from agent1.risk.engine import assess_capital, can_enter
from agent1.types import (
    Book,
    DayState,
    FlattenNowEquity,
    Mark,
    MarketSnapshot,
    RegimeName,
    Side,
    Signal,
)
from tests.conftest import make_bars

NOW = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)


def _snap(sym: str, book: Book | None):
    pair_bars = make_bars([1, 2, 3], symbol=sym)
    books = {sym: book} if book is not None else {}
    return MarketSnapshot(
        marks={sym: Mark(sym, 1.0, ("kraken", "coinbase"), NOW)},
        books=books,
        funding=(),
        btc_4h_bars=(),
        bars={sym: pair_bars},
        bars_4h={},
        as_of=NOW,
    )


def test_one_no_bid_scan_is_not_jail(tmp_cfg):
    snap = _snap("SCAM/USD", None)
    jailed = observe(tmp_cfg, snap, frozenset({"SCAM/USD"}), NOW)
    assert "SCAM/USD" not in jailed
    assert view(tmp_cfg)["n"] == 0


def test_five_no_bid_scans_lock(tmp_cfg):
    snap = _snap("SCAM/USD", None)
    listed = frozenset({"SCAM/USD"})
    for _ in range(4):
        assert "SCAM/USD" not in observe(tmp_cfg, snap, listed, NOW)
    jailed = observe(tmp_cfg, snap, listed, NOW)
    assert "SCAM/USD" in jailed
    shown = view(tmp_cfg)
    assert shown["n"] == 1
    assert shown["inmates"][0]["asset"] == "SCAM"
    assert shown["inmates"][0]["reason"] == "NO BID"
    assert "honeypot" not in shown["note"].lower()
    assert "rug" not in shown["note"].lower()
    assert "Kraken" in shown["note"]


def test_five_clean_scans_free(tmp_cfg):
    bad = _snap("SCAM/USD", None)
    good = _snap("SCAM/USD", Book("SCAM/USD", "kraken", 1.0, 1.01, NOW))
    listed = frozenset({"SCAM/USD"})
    for _ in range(5):
        observe(tmp_cfg, bad, listed, NOW)
    for _ in range(4):
        assert "SCAM/USD" in observe(tmp_cfg, good, listed, NOW)
    assert "SCAM/USD" not in observe(tmp_cfg, good, listed, NOW)


def test_fiat_never_jailed(tmp_cfg):
    snap = _snap("EUR/USD", None)
    jailed = frozenset()
    for _ in range(8):
        jailed = observe(tmp_cfg, snap, frozenset(), NOW)
    assert "EUR/USD" not in jailed


def test_classify_no_kraken():
    assert classify("MEME/USD", None, frozenset(), ("USD", "USDT", "USDC")) == "no_kraken"


def test_classify_sellable():
    book = Book("BTC/USD", "kraken", 99.0, 100.0, NOW)
    assert classify("BTC/USD", book, frozenset({"BTC/USD"}), ("USD",)) is None


def test_can_enter_refuses_jailed(tmp_cfg):
    flat = FlattenNowEquity(5000, 5000, (), True)
    cap = assess_capital(flat, 5000, False, tmp_cfg)
    v = can_enter(
        signal=Signal("SCAM/USD", Side.BUY, "test", "donchian_breakout", 1.0),
        cfg=tmp_cfg,
        day=DayState("2026-06-01", 5000, False, 0, False, 0.0),
        capital=cap,
        flat=flat,
        positions=(),
        locks=(),
        now=NOW,
        btc_regime=RegimeName.TREND,
        kraken_listed=True,
        entries_this_bar=0,
        open_seats=15,
        mark=Mark("SCAM/USD", 1.0, ("kraken", "coinbase"), NOW),
        book=Book("SCAM/USD", "kraken", 1.0, 1.01, NOW),
        pair_regime=RegimeName.TREND,
        jailed=True,
    )
    assert v.allowed is False
    assert "jail" in v.reason.lower()
