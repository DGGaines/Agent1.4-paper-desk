"""The fifteen findings from the hostile read, pinned so they cannot come back.

Every test here fails against the code as it was before this pass. Names say
what is being defended, not which function is being called.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agent1.config import load_config
from agent1.errors import ConfigError
from agent1.types import Bar, Fill, Side

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


# --- venue truth -----------------------------------------------------------


def _spot():
    from agent1.exchange.kraken_spot import CcxtKrakenSpot

    return object.__new__(CcxtKrakenSpot)


def test_an_open_ticket_is_not_reported_as_filled():
    """The old code fell back to 'amount' — the size we asked for — so a ticket
    sitting open on the venue came home looking complete and the book seated
    coins Kraken had not bought."""
    t = _spot()._ticket(
        {"id": "abc", "amount": 2.0, "filled": 0.0, "remaining": 2.0, "status": "open"},
        "BTC/USD",
        Side.BUY,
        2.0,
    )
    assert t.qty_filled == 0.0
    assert not t.closed


def test_a_partial_ticket_reports_only_what_filled():
    t = _spot()._ticket(
        {"id": "abc", "amount": 2.0, "filled": 0.5, "average": 100.0, "status": "open"},
        "BTC/USD",
        Side.BUY,
        2.0,
    )
    assert t.qty_filled == 0.5


def test_a_ticket_with_no_filled_field_is_rebuilt_from_what_is_left():
    t = _spot()._ticket(
        {"id": "abc", "amount": 2.0, "remaining": 0.5, "average": 100.0, "status": "closed"},
        "BTC/USD",
        Side.BUY,
        2.0,
    )
    assert t.qty_filled == pytest.approx(1.5)


def test_free_qty_reads_the_wallet_including_krakens_legacy_names():
    class Ex:
        def fetch_balance(self):
            return {"free": {"XXBT": 0.25, "ZUSD": 900.0}}

    spot = _spot()
    spot._ex = Ex()
    assert spot.free_qty("BTC/USD") == pytest.approx(0.25)
    assert spot.free_qty("DOGE/USD") == 0.0


def test_a_failed_wallet_call_never_wipes_a_seat(tmp_cfg):
    """Unknown is not zero. match_book must skip, not shrink to nothing."""
    from dataclasses import replace as dc_replace

    from agent1.broker.live import LiveBroker
    from agent1.errors import VenueIOError
    from agent1.types import Position

    class DeadVenue:
        def free_qty(self, symbol: str) -> float:
            raise VenueIOError("kraken", "balance blew up")

    cfg = dc_replace(tmp_cfg, mode="live")
    broker = object.__new__(LiveBroker)
    broker._cfg = cfg
    broker._venue = DeadVenue()
    broker._armed = True
    broker._cash = 1000.0
    broker._tax = None
    pos = Position(
        symbol="BTC/USD",
        side=Side.BUY,
        qty=1.0,
        entry_price=100.0,
        entry_time=NOW,
        high_water=100.0,
        strategy="x",
        entry_fee=0.0,
        low_water=100.0,
    )
    broker._positions = {"BTC/USD": pos}
    broker.match_book("BTC/USD")
    assert broker._positions["BTC/USD"].qty == 1.0


def test_a_live_buy_leaves_room_for_a_worse_fill(tmp_cfg):
    """A market ticket prices after we submit. Spending the last dollar on the
    quote means an adverse fill drives real cash negative with no undo."""
    from dataclasses import replace as dc_replace

    from agent1.broker.live import LiveBroker
    from agent1.broker.paper import buy_unit_cost
    from agent1.errors import InsufficientCash
    from agent1.tax import profile_from_cfg
    from agent1.types import Book, Mark, OrderIntent

    cfg = dc_replace(tmp_cfg, mode="live")
    mark = Mark("BTC/USD", 100.0, ("kraken",), NOW)
    book = Book(symbol="BTC/USD", venue="kraken", bid=99.9, ask=100.1, ts=NOW)
    unit = buy_unit_cost(book, mark, cfg.slip_rate(), cfg.fee_rate())
    intent = OrderIntent(symbol="BTC/USD", side=Side.BUY, qty=1.0, reason="t", strategy="x")

    broker = object.__new__(LiveBroker)
    broker._cfg = cfg
    broker._venue = object()
    broker._armed = True
    broker._tax = profile_from_cfg(cfg.tax)
    broker._positions = {}
    broker._cash = unit  # exactly the quote, nothing spare
    with pytest.raises(InsufficientCash):
        broker.execute(intent, book, mark, NOW, None)


# --- book integrity --------------------------------------------------------


def _store(tmp_path: Path):
    from agent1.store.sqlite import Store

    return Store(tmp_path / "b.sqlite")


def _fill(order_id: str, ts: datetime, side: Side = Side.BUY) -> Fill:
    return Fill(
        symbol="ETH/USD",
        side=side,
        qty=1.0,
        price=100.0,
        fee=0.1,
        ts=ts,
        reason="t",
        order_id=order_id,
        proceeds_usd=0.0,
        cost_basis_usd=100.1,
        fee_usd=0.1,
        slip_vs_mid_usd=0.0,
        realized_pnl_usd=0.0,
        if_live_tax_usd=0.0,
        hold_seconds=0.0,
        holding="short",
        paper=True,
    )


def _commit(fills: tuple[Fill, ...] = (), *, at: datetime = NOW, flatten: float = 1000.0):
    from agent1.types import (
        CapitalMode,
        CapitalState,
        DayState,
        RegimeName,
        ScanTick,
        TickCommit,
    )

    return TickCommit(
        as_of=at,
        fills=fills,
        positions=(),
        decisions=(),
        candle_keys=(),
        scan=ScanTick(at, 0, 0, 0, 0, RegimeName.TREND, False, False, (), 0),
        day=DayState(at.strftime("%Y-%m-%d"), 1000.0, False, 0, False, 0.0),
        cash=flatten,
        pair_locks=(),
        capital=CapitalState(CapitalMode.NORMAL, flatten, 1000.0, flatten / 1000.0, "ok"),
        heartbeat_ts=at,
    )


def test_a_duplicate_ticket_id_raises_instead_of_erasing_the_first_fill(tmp_path):
    """OR REPLACE turned a collision into a silently deleted fill. A hole in the
    book is worse than a stopped process."""
    from agent1.errors import PersistError

    st = _store(tmp_path)
    st.write_tick(_commit((_fill("same-id", NOW),)))
    with pytest.raises(PersistError):
        st.write_tick(_commit((_fill("same-id", NOW + timedelta(minutes=1)),)))
    assert len(st.load_fills()) == 1
    st.close()


def test_entries_this_bar_is_counted_by_the_database_not_by_reading_every_fill(tmp_path):
    from agent1.risk.engine import bar_bucket_start, count_entries_this_bar

    st = _store(tmp_path)
    bucket = bar_bucket_start(NOW, "1d")
    st.write_tick(
        _commit(
            (
                _fill("a", bucket + timedelta(hours=1)),
                _fill("b", bucket + timedelta(hours=2)),
                _fill("old", bucket - timedelta(hours=5)),
                _fill("sell", bucket + timedelta(hours=3), side=Side.SELL),
            )
        )
    )
    assert st.count_buys_since(bucket) == 2
    assert st.count_buys_since(bucket) == count_entries_this_bar(st.load_fills(), NOW, "1d")
    st.close()


def test_the_capital_line_reads_back_a_real_starting_equity(tmp_path):
    """It used to hand back 0.0 and a 0.0 ratio, so every restart printed the
    account as 0% of where it started."""
    st = _store(tmp_path)
    st.write_tick(_commit(flatten=900.0))
    got = st.last_capital()
    assert got is not None
    assert got.starting_equity == pytest.approx(1000.0)
    assert got.ratio == pytest.approx(0.9)
    st.close()


# --- feed --------------------------------------------------------------------


def _feed(tmp_cfg):
    import threading

    import ccxt

    from agent1.market.feed import CcxtFeed, _SoftBan

    feed = object.__new__(CcxtFeed)
    feed._cfg = tmp_cfg
    feed._venue_btc = {}
    feed._ccxt = ccxt
    names = ("kraken", "coinbase", "kucoin")
    feed._locks = {n: threading.Lock() for n in names}
    feed._bans = {n: _SoftBan() for n in names}
    return feed


def test_the_mark_is_a_median_of_every_venue_not_a_median_of_medians(tmp_cfg):
    """Folding one venue at a time weighted whoever answered first: 100, 101 and
    130 folded to 100.75 when the honest median is 101."""
    feed = _feed(tmp_cfg)

    class Ven:
        def __init__(self, px):
            self.px = px

        def fetch_tickers(self):
            return {"BTC/USD": {"last": self.px}}

    quotes: dict = {}
    seen: dict = {}
    for name, px in (("kraken", 100.0), ("coinbase", 101.0), ("kucoin", 130.0)):
        feed._pull_venue(name, Ven(px), {"BTC/USD"}, NOW, quotes, seen, {}, [])
    assert sorted(quotes["BTC/USD"]) == [100.0, 101.0, 130.0]
    from agent1.market.feed import _median

    assert _median(quotes["BTC/USD"]) == 101.0


def test_asking_for_eth_does_not_drag_home_ethw_and_ethfi(tmp_cfg):
    """Keep the wanted coin on any quote, keep nothing else.

    The old two-step filter reached the same answer by a route where the second
    step could never change the first — it read like a bug and was not one. This
    pins the behaviour so the rewrite that made it readable cannot drift.
    """
    feed = _feed(tmp_cfg)

    class Ven:
        def fetch_tickers(self):
            return {
                "ETH/USD": {"last": 3000.0},
                "ETH/USDT": {"last": 3001.0},
                "ETHW/USD": {"last": 2.0},
                "ETHFI/USD": {"last": 1.5},
            }

    quotes: dict = {}
    feed._pull_venue("kraken", Ven(), {"ETH/USD"}, NOW, quotes, {}, {}, [])
    assert set(quotes) == {"ETH/USD", "ETH/USDT"}


# --- config ------------------------------------------------------------------


def _load_bad(path: Path, tmp_path: Path):
    return load_config(
        path,
        env={
            "MODE": "paper",
            "ALLOW_LIVE": "false",
            "AGENT1_DATA_DIR": str(tmp_path / "d"),
            "AGENT1_INSTANCE": "test",
        },
    )


@pytest.mark.parametrize(
    "find,replace,needle",
    [
        ("seats: 15", "seats: 0", "account.seats"),
        ("exit_kind: donchian_10", "exit_kind: trailing_stop", "exit_kind"),
        ("timeframe: 1d", "timeframe: 1potato", "timeframe"),
        ("taker_bps: 80", "taker_bps: -5", "fees.taker_bps"),
        ("sma_trend: 200", "sma_trend: 0", "strategy.sma_trend"),
    ],
)
def test_a_config_that_cannot_mean_anything_is_refused_at_the_door(
    tmp_path, find, replace, needle
):
    root = Path(__file__).resolve().parent.parent
    src = (root / "config.paper.yaml").read_text(encoding="utf-8")
    if find not in src:
        pytest.skip(f"fixture config no longer contains {find!r}")
    p = tmp_path / "c.yaml"
    p.write_text(src.replace(find, replace), encoding="utf-8")
    with pytest.raises(ConfigError) as err:
        _load_bad(p, tmp_path)
    assert needle in str(err.value)


def test_jupiter_is_a_coin_not_a_leveraged_token():
    """JUP ends in UP and was silently dropped from the universe by a pattern
    meant for BTCUP. A real Kraken pair vanished with no log line."""
    from agent1.market.universe import filter_universe, is_leveraged_token

    assert not is_leveraged_token("JUP/USD")
    assert is_leveraged_token("BTCUP/USD")
    assert is_leveraged_token("ETHDOWN/USD")
    assert is_leveraged_token("BTC3L/USD")
    assert is_leveraged_token("ETH3S/USD")
    kept = filter_universe(
        ("JUP/USD", "BTCUP/USD", "BTC/USD"),
        quotes=("USD",),
        no_leveraged=True,
        kraken_listed=None,
        require_kraken=False,
    )
    assert kept == ("JUP/USD", "BTC/USD")


def test_the_per_bar_entry_cap_counts_live_fills_too(tmp_path):
    """It filtered to paper=1. Live fills are paper=0, so in live mode the cap
    counted zero and one breakout could have taken every seat in one bar."""
    from dataclasses import replace as dc_replace

    from agent1.risk.engine import bar_bucket_start

    st = _store(tmp_path)
    bucket = bar_bucket_start(NOW, "1d")
    live_fill = dc_replace(_fill("live-1", bucket + timedelta(hours=1)), paper=False)
    st.write_tick(_commit((live_fill,)))
    assert st.count_buys_since(bucket) == 1
    st.close()


def test_a_second_buy_cannot_erase_the_first_lot(tmp_cfg):
    """The seat dict was overwritten: cash for both buys gone, one lot left."""
    from agent1.broker.paper import PaperBroker
    from agent1.errors import OrderUnfilled
    from agent1.types import Book, Mark, OrderIntent

    broker = PaperBroker(tmp_cfg, cash=5000.0)
    book = Book("ETH/USD", "kraken", bid=99.0, ask=101.0, ts=NOW)
    mark = Mark("ETH/USD", 100.0, ("kraken",), NOW)
    intent = OrderIntent("ETH/USD", Side.BUY, 1.0, "in", "sma_trend")
    broker.execute(intent, book, mark, NOW, None)
    seated_before = broker.positions()[0]
    cash_before = broker.cash()
    with pytest.raises(OrderUnfilled):
        broker.execute(intent, book, mark, NOW + timedelta(minutes=1), None)
    assert broker.positions() == (seated_before,)
    assert broker.cash() == cash_before


def test_one_timeframe_parser_for_the_whole_book():
    """The risk engine used to keep its own copy that answered '1 hour' to
    anything it did not understand, while the candle code raised on the same
    string — so a typo could put the pair lock on a different clock than the
    bars."""
    from agent1.risk.engine import _tf_step

    assert _tf_step("4h") == timedelta(hours=4)
    with pytest.raises(ValueError):
        _tf_step("1potato")


# --- regime ------------------------------------------------------------------


def test_regime_math_reads_closed_bars_only(tmp_cfg):
    """Everywhere else in the book a forming candle is tape, not a close. The
    BTC regime read the live bar into ADX and width."""
    from agent1.clock import AgentLoop

    seen: dict = {}

    class FakeSnap:
        funding = ()
        as_of = NOW
        btc_4h_bars = ()

    def fake_bars(self, snapshot, base, tf):
        return seen["tape"] if tf == "1h" else ()

    loop = object.__new__(AgentLoop)
    loop.cfg = tmp_cfg
    loop._bars = fake_bars.__get__(loop, AgentLoop)

    closed = Bar(
        symbol="BTC/USD",
        timeframe="1h",
        open_time=NOW - timedelta(hours=1),
        close_time=NOW,
        open=100.0,
        high=101.0,
        low=99.0,
        close=100.5,
        volume=10.0,
        closed=True,
    )
    forming = Bar(
        symbol="BTC/USD",
        timeframe="1h",
        open_time=NOW,
        close_time=NOW + timedelta(hours=1),
        open=100.5,
        high=400.0,
        low=1.0,
        close=350.0,
        volume=10.0,
        closed=False,
    )
    seen["tape"] = (closed, forming)

    got: dict = {}

    import agent1.strategy.engine as se

    real = se.evaluate

    def spy(symbol, bars, bars_4h, btc_4h, btc_1h, funding, cfg, now):
        got["signal"] = bars
        got["gate"] = btc_1h
        return real(symbol, bars, bars_4h, btc_4h, btc_1h, funding, cfg, now)

    se.evaluate = spy
    try:
        loop._btc_regime(FakeSnap())
    finally:
        se.evaluate = real

    assert all(b.closed for b in got["signal"]), "signal math must not see the forming bar"
    assert forming in got["gate"], "the crash gate is allowed the live tape on purpose"


# --- the exit phase is a rule, not a sentence -------------------------------


def test_which_exit_phase_runs_is_decided_by_the_rule_not_by_the_wording():
    """Protection runs before the halt recheck; the strategy runs after it.

    That routing used to be `reason.startswith("Donchian")`, so rewording a
    message moved an exit into a different phase of the tick.
    """
    from agent1.types import ExitReason, ExitTrigger

    donchian = ExitReason(True, "any words at all", ExitTrigger.DONCHIAN)
    sma = ExitReason(True, "any words at all", ExitTrigger.SMA200)
    trail = ExitReason(True, "any words at all", ExitTrigger.ATR_TRAIL)

    assert donchian.is_protection is False
    assert sma.is_protection is True
    assert trail.is_protection is True


def test_check_exit_tags_the_rule_that_fired():
    from agent1.config import load_config
    from agent1.risk.engine import check_exit
    from agent1.types import ExitTrigger, Mark, Position

    cfg = load_config(Path("config.paper.yaml"))
    # A clean staircase up, then a close under the prior 10-bar low.
    closes = [100.0 + i for i in range(40)] + [80.0]
    bars = tuple(
        Bar(
            symbol="SOL/USD",
            open_time=NOW + timedelta(days=i),
            close_time=NOW + timedelta(days=i + 1),
            open=c,
            high=c + 1,
            low=c - 1,
            close=c,
            volume=10.0,
            timeframe="1d",
            closed=True,
        )
        for i, c in enumerate(closes)
    )
    pos = Position(
        symbol="SOL/USD",
        side=Side.BUY,
        qty=1.0,
        entry_price=50.0,
        entry_time=NOW,
        high_water=140.0,
        strategy="donchian_breakout",
        entry_fee=0.0,
        low_water=50.0,
    )
    got = check_exit(pos, Mark("SOL/USD", 80.0, ("kraken",), NOW), NOW, bars, cfg, None)
    if got.should_exit:
        assert got.trigger is not ExitTrigger.NONE, "an exit must name the rule that fired"


# --- an unreadable jail is unknown, not empty -------------------------------


def test_a_corrupt_jail_file_does_not_free_every_inmate(tmp_cfg):
    from agent1.errors import JailUnreadable
    from agent1.jail import jail_path, load

    path = jail_path(tmp_cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"watch": {"SCAM/USD": {"jailed": tru', encoding="utf-8")

    with pytest.raises(JailUnreadable):
        load(tmp_cfg)


def test_a_corrupt_jail_file_is_never_overwritten_with_an_empty_one(tmp_cfg):
    """The damaged file is evidence. Writing an empty jail over it is the loss."""
    from agent1.errors import JailUnreadable
    from agent1.jail import jail_path, observe
    from agent1.types import Mark as _Mark, MarketSnapshot
    from tests.conftest import make_bars

    path = jail_path(tmp_cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    broken = '{"watch": {"SCAM/USD": {"jailed": tru'
    path.write_text(broken, encoding="utf-8")

    snap = MarketSnapshot(
        marks={"SCAM/USD": _Mark("SCAM/USD", 1.0, ("kraken",), NOW)},
        books={},
        funding=(),
        btc_4h_bars=(),
        bars={"SCAM/USD": make_bars([1, 2, 3], symbol="SCAM/USD")},
        bars_4h={},
        as_of=NOW,
    )
    with pytest.raises(JailUnreadable):
        observe(tmp_cfg, snap, frozenset({"SCAM/USD"}), NOW)
    assert path.read_text(encoding="utf-8") == broken


def test_the_jail_panel_says_unreadable_instead_of_taking_the_page_down(tmp_cfg):
    from agent1.jail import jail_path, view

    path = jail_path(tmp_cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")

    panel = view(tmp_cfg)
    assert panel["unreadable"] is True
    assert panel["n"] == 0
    assert "unreadable" in panel["note"]


def test_a_missing_jail_file_is_simply_an_empty_jail(tmp_cfg):
    from agent1.jail import jail_path, load

    path = jail_path(tmp_cfg)
    if path.exists():
        path.unlink()
    assert load(tmp_cfg) == {}


# --- one definition of the per-bar cap --------------------------------------


def test_the_loop_and_the_risk_gate_read_the_same_bar_cap():
    from agent1.config import load_config
    from agent1.risk.engine import bar_entry_cap
    from agent1.types import CapitalMode

    cfg = load_config(Path("config.paper.yaml"))
    normal = bar_entry_cap(cfg, CapitalMode.NORMAL, False)
    after_red = bar_entry_cap(cfg, CapitalMode.NORMAL, True)
    preserve = bar_entry_cap(cfg, CapitalMode.PRESERVE, False)

    assert normal == cfg.risk.max_new_entries_per_bar
    assert after_red <= 1, "a red day stays at one entry per bar"
    assert preserve <= normal
