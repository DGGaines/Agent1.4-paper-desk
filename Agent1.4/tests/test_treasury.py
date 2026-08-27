"""Treasury ledger, rolling costs, sell-ticket fields, no withdraw API."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agent1.broker.live import LiveBroker
from agent1.broker.paper import PaperBroker
from agent1.errors import TreasuryError
from agent1.exchange.kraken_account import (
    FakeKrakenAccount,
    KrakenKeyPolicy,
    UnavailableKrakenAccount,
    assert_trade_only_keys,
)
from agent1.store.sqlite import Store
from agent1.tax import profile_from_cfg
from agent1.treasury import deposit, ensure_seed, sweep, unfund
from agent1.treasury.__main__ import _parser
from agent1.treasury.policy import allocated_capital, cost_window_from_fills, costs_strip, sweepable_usd
from agent1.types import (
    Book,
    Fill,
    Mark,
    OrderIntent,
    Position,
    Side,
    TreasuryEvent,
    TreasuryKind,
)


NOW = datetime(2026, 8, 20, 15, 0, tzinfo=timezone.utc)


def _event(kind: TreasuryKind, amount: float, i: int = 1) -> TreasuryEvent:
    return TreasuryEvent(id=i, ts=NOW, kind=kind, amount=amount, ref="t", note="")


def test_allocated_ignores_sweeps_subtracts_unfunds():
    events = (
        _event(TreasuryKind.SEED, 5000, 1),
        _event(TreasuryKind.DEPOSIT, 1000, 2),
        _event(TreasuryKind.SWEEP, 200, 3),
        _event(TreasuryKind.UNFUND, 500, 4),
    )
    assert allocated_capital(events) == 5500.0


def test_allocated_counts_rung_keep_ignores_bank():
    events = (
        _event(TreasuryKind.SEED, 5000, 1),
        _event(TreasuryKind.RUNG_KEEP, 500, 2),
        _event(TreasuryKind.BANK, 500, 3),
    )
    assert allocated_capital(events) == 5500.0
    from agent1.treasury.policy import banked_usd, rung_ready

    assert banked_usd(events) == 500.0
    assert rung_ready(
        flatten_equity=6000.0,
        allocated=5000.0,
        cash=6000.0,
        complete=True,
        halted=False,
    )
    assert not rung_ready(
        flatten_equity=6000.0,
        allocated=5000.0,
        cash=100.0,
        complete=True,
        halted=False,
    )


def test_growth_rung_pair_is_one_commit(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    from agent1.types import TreasuryEventDraft

    a = TreasuryEventDraft(NOW, TreasuryKind.BANK, 500.0, "growth rung", "bank")
    b = TreasuryEventDraft(NOW, TreasuryKind.RUNG_KEEP, 500.0, "growth rung", "keep")
    first, second = store.write_treasury_pair(a, b, cash_after=5500.0, mark_applied=True)
    events = store.load_treasury_events()
    assert len(events) == 2
    assert first.kind is TreasuryKind.BANK
    assert second.kind is TreasuryKind.RUNG_KEEP
    assert allocated_capital(events) == 500.0


def test_banking_a_rung_does_not_trip_the_sit_line(tmp_cfg, tmp_path):
    """The rung moves $500 out of the trading book. That is not a drawdown.

    Equity drops $500 while the pile rises $500. Measured against equity rows
    from before the bank that reads as an 8% fall and would freeze every seat,
    so money moving restarts the sit window.
    """
    from agent1.clock import AgentLoop
    from agent1.journal import Journal
    from agent1.lock import ProcessLock
    from agent1.market.feed import FakeFeed
    from agent1.notify import Notifier
    from agent1.persist import DurableRecorder
    from agent1.risk.engine import sit_floor
    from agent1.types import FlattenNowEquity, Mark, MarketSnapshot, TreasuryEventDraft
    from tests.conftest import make_bars, rising

    now = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)
    store = Store(tmp_path / "t.sqlite")
    lock = ProcessLock(tmp_path / "agent.lock")
    lock.acquire()
    rec = DurableRecorder(store, Journal(tmp_path / "j.txt"), lock)
    broker = PaperBroker(tmp_cfg, cash=6000)
    btc_1h = make_bars(rising(30, 100, 0.1), symbol="BTC/USD")
    btc_4h = make_bars(rising(60, 100, 0.2), symbol="BTC/USD", tf="4h")
    snap = MarketSnapshot(
        marks={"BTC/USD": Mark("BTC/USD", 110.0, ("kraken", "coinbase"), now)},
        books={},
        funding=(),
        btc_4h_bars=btc_4h,
        bars={"BTC/USD": btc_1h},
        bars_4h={"BTC/USD": btc_4h},
        as_of=now,
    )
    loop = AgentLoop(
        tmp_cfg, FakeFeed(snap, top=("BTC/USD",)), broker, store, rec,
        Notifier(tmp_path / "a.txt"),
        now_fn=lambda: now,
    )
    # The book ran up to $6,000 before the rung.
    grew = FlattenNowEquity(6000.0, 6000.0, (), True)
    assert loop._window_peak(grew, now) == 6000.0

    bank = TreasuryEventDraft(now, TreasuryKind.BANK, 500.0, "growth rung", "bank")
    keep = TreasuryEventDraft(now, TreasuryKind.RUNG_KEEP, 500.0, "growth rung", "keep")
    store.write_treasury_pair(bank, keep, cash_after=5500.0, mark_applied=True)
    loop._refresh_allocation()

    after = FlattenNowEquity(5500.0, 5500.0, (), True)
    assert loop._allocated == 5500.0
    assert loop._money_moved_at == now
    peak = loop._window_peak(after, now)
    assert peak == 5500.0, "the window must not remember pre-bank equity"
    assert sit_floor(tmp_cfg, peak) < 5500.0


def test_sweepable_matches_ramp_numeric_example():
    # RAMP.md: seed $5,000, round-trip +$99.22, tax $25.70, fee $5 → $68.52
    cash = 5099.22
    allocated = 5000.0
    sw = sweepable_usd(
        cash=cash,
        allocated=allocated,
        flatten_equity=cash,
        complete=True,
        halted=False,
        cash_reserve_pct=0.10,
        min_operating_cash=100.0,
        if_live_tax_ytd=25.70,
        withdraw_fee_usd=5.0,
    )
    assert abs(sw - 68.52) < 0.02


def test_sweepable_zero_when_halted_or_incomplete_or_no_profit():
    kwargs = dict(
        cash=6000.0,
        allocated=5000.0,
        flatten_equity=6000.0,
        complete=True,
        halted=False,
        cash_reserve_pct=0.10,
        min_operating_cash=100.0,
        if_live_tax_ytd=0.0,
        withdraw_fee_usd=5.0,
    )
    assert sweepable_usd(**{**kwargs, "halted": True}) == 0.0
    assert sweepable_usd(**{**kwargs, "complete": False}) == 0.0
    assert sweepable_usd(**{**kwargs, "flatten_equity": 4999.0}) == 0.0


def test_deposit_sweep_unfund_via_store(tmp_cfg, tmp_path):
    store = Store(tmp_path / "t.sqlite")
    ev = ensure_seed(store, tmp_cfg, NOW)
    assert ev is not None
    assert ev.kind is TreasuryKind.SEED
    assert ev.amount == tmp_cfg.account.starting_equity
    assert store.treasury_count() == 1
    assert ensure_seed(store, tmp_cfg, NOW) is None  # first boot only

    dep = deposit(store, tmp_cfg, 500.0, "kraken ACH", "test", NOW)
    assert dep.kind is TreasuryKind.DEPOSIT
    events = store.load_treasury_events()
    assert allocated_capital(events) == 5500.0

    # Sweep of principal is refused (no profit, no marks / flatten == cash == seed+dep).
    with pytest.raises(TreasuryError):
        sweep(store, tmp_cfg, 5000.0, "bank", "", NOW, marks={})

    # Unfund ok with zero seats and leftover cash.
    un = unfund(store, tmp_cfg, 200.0, "leave some", "", NOW)
    assert un.kind is TreasuryKind.UNFUND
    assert allocated_capital(store.load_treasury_events()) == 5300.0


def test_unfund_refused_with_open_seat(tmp_cfg, tmp_path):
    from agent1.types import CapitalMode, CapitalState, DayState, RegimeName, ScanTick, TickCommit

    store = Store(tmp_path / "t.sqlite")
    ensure_seed(store, tmp_cfg, NOW)
    pos = Position("ETH/USD", Side.BUY, 1.0, 100.0, NOW, 100, "sma_trend")
    store.write_tick(
        TickCommit(
            as_of=NOW,
            fills=(),
            positions=(pos,),
            decisions=(),
            candle_keys=(),
            scan=ScanTick(NOW, 0, 0, 0, 0, RegimeName.TREND, False, False, (), 0),
            day=DayState("2026-08-20", 5000, False, 0, False, 0.0),
            cash=5000.0,
            pair_locks=(),
            capital=CapitalState(CapitalMode.NORMAL, 5000, 5000, 1.0, "ok"),
            heartbeat_ts=NOW,
        )
    )
    with pytest.raises(TreasuryError, match="open seats"):
        unfund(store, tmp_cfg, 100.0, "no", "", NOW)


def test_sell_fill_has_cost_fields(tmp_cfg):
    broker = PaperBroker(tmp_cfg, cash=5000)
    book = Book("ETH/USD", "kraken", bid=99.0, ask=101.0, ts=NOW)
    mark = Mark("ETH/USD", 100.0, ("kraken",), NOW)
    fee = 1.0 * 101.0 * tmp_cfg.fee_rate()
    pos = Position("ETH/USD", Side.BUY, 1.0, 101.0, NOW, 101.0, "sma_trend",
        entry_fee=fee,
    )
    buy = broker.execute(OrderIntent("ETH/USD", Side.BUY, 1.0, "in", "sma_trend"), book, mark, NOW, pos)
    later = NOW + timedelta(days=2)
    sell_book = Book("ETH/USD", "kraken", bid=200.0, ask=202.0, ts=later)
    sell_mark = Mark("ETH/USD", 201.0, ("kraken",), later)
    sell = broker.execute(OrderIntent("ETH/USD", Side.SELL, 1.0, "out", "sma_trend"), sell_book, sell_mark, later, None)
    assert sell.side is Side.SELL
    assert sell.proceeds_usd == pytest.approx(200.0)
    assert sell.cost_basis_usd == pytest.approx(buy.price + buy.fee)
    assert sell.fee_usd == pytest.approx(200.0 * tmp_cfg.fee_rate())
    assert sell.slip_vs_mid_usd == pytest.approx(1.0)  # mid 201 vs bid 200
    assert sell.realized_pnl_usd == pytest.approx(200.0 - sell.fee_usd - sell.cost_basis_usd)
    assert sell.if_live_tax_usd > 0.0
    assert sell.hold_seconds == pytest.approx(2 * 24 * 3600)
    assert sell.holding == "short"
    assert sell.paper is True
    # the ticket carries the entry fee, so the costs panel can show a real round trip
    assert sell.entry_fee_usd == pytest.approx(buy.fee_usd)


def test_rolling_costs_today_and_since_seed(tmp_cfg):
    today = NOW
    yesterday = NOW - timedelta(days=1)
    buy = Fill(
        symbol="ETH/USD",
        side=Side.BUY,
        qty=1.0,
        price=100.0,
        fee=0.26,
        ts=yesterday,
        reason="in",
        order_id="b1",
        proceeds_usd=0.0,
        cost_basis_usd=100.26,
        fee_usd=0.26,
        slip_vs_mid_usd=0.0,
        realized_pnl_usd=0.0,
        if_live_tax_usd=0.0,
        hold_seconds=0.0,
        holding="short",
        paper=True,
    )
    sell = Fill(
        symbol="ETH/USD",
        side=Side.SELL,
        qty=1.0,
        price=200.0,
        fee=0.52,
        ts=today,
        reason="out",
        order_id="s1",
        proceeds_usd=200.0,
        cost_basis_usd=100.26,
        fee_usd=0.52,
        slip_vs_mid_usd=1.0,
        realized_pnl_usd=99.22,
        if_live_tax_usd=25.70,
        hold_seconds=86400.0,
        holding="short",
        paper=True,
        entry_fee_usd=0.26,
    )
    strip = costs_strip(
        fills=(buy, sell),
        positions=(),
        marks={},
        now=today,
        cfg=tmp_cfg,
        tax_profile=profile_from_cfg(tmp_cfg.tax),
    )
    assert strip.empty is False
    assert strip.today.fees_usd == pytest.approx(0.52)
    assert strip.today.if_live_tax_usd == pytest.approx(25.70)
    assert strip.since_seed.fees_usd == pytest.approx(0.78)
    assert strip.since_seed.slip_usd == pytest.approx(1.0)
    # gross is the price move only: 200 out, 100 in. No fee hiding inside it.
    assert strip.since_seed.gross_realized_pnl == pytest.approx(100.0)
    # the three shown rows reconcile: gross - fees = after fees
    assert strip.since_seed.net_after_fees_slip == pytest.approx(100.0 - 0.78)
    assert strip.since_seed.net_after_fees_slip == pytest.approx(sell.realized_pnl_usd)
    assert strip.since_seed.net_after_if_live_tax == pytest.approx(99.22 - 25.70)
    for w in (strip.today, strip.since_seed, strip.unrealized):
        assert w.net_after_fees_slip == pytest.approx(w.gross_realized_pnl - w.fees_usd)
        assert w.net_after_if_live_tax == pytest.approx(w.net_after_fees_slip - w.if_live_tax_usd)
    buys_only = costs_strip(
        fills=(buy,),
        positions=(),
        marks={},
        now=today,
        cfg=tmp_cfg,
        tax_profile=profile_from_cfg(tmp_cfg.tax),
    )
    # a buy fee is money gone even with nothing closed — it cannot print as $0.00
    assert buys_only.since_seed.fees_usd == pytest.approx(0.26)
    assert buys_only.since_seed.gross_realized_pnl == 0.0
    assert buys_only.since_seed.net_after_fees_slip == pytest.approx(-0.26)
    # empty book still has a line
    empty = costs_strip(
        fills=(),
        positions=(),
        marks={},
        now=today,
        cfg=tmp_cfg,
        tax_profile=profile_from_cfg(tmp_cfg.tax),
    )
    assert empty.empty is True
    assert "no fills yet" in empty.empty_line
    assert "80 bps in" in empty.law_line
    assert "80 bps out" in empty.law_line
    assert "if-live tax" in empty.law_line.lower()


def test_old_sell_rows_get_their_entry_fee_back(tmp_cfg, tmp_path):
    """A book written before entry_fee_usd existed must not subtract the buy fee twice."""
    import sqlite3

    from agent1.store.sqlite import Store

    path = tmp_path / "legacy.sqlite"
    Store(path)

    raw = sqlite3.connect(path)
    raw.execute(
        "INSERT INTO orders (order_id, ts, symbol, side, qty, price, fee, reason,"
        " proceeds_usd, cost_basis_usd, fee_usd, realized_pnl_usd, entry_fee_usd)"
        " VALUES ('b1','2026-08-20T10:00:00+00:00','ETH/USD','buy',1.0,100.0,0.80,'in',"
        " 0.0, 100.80, 0.80, 0.0, 0.0)"
    )
    raw.execute(
        "INSERT INTO orders (order_id, ts, symbol, side, qty, price, fee, reason,"
        " proceeds_usd, cost_basis_usd, fee_usd, realized_pnl_usd, entry_fee_usd)"
        " VALUES ('s1','2026-08-21T10:00:00+00:00','ETH/USD','sell',1.0,200.0,1.60,'out',"
        " 200.0, 100.80, 1.60, 97.60, 0.0)"
    )
    raw.commit()
    raw.close()

    reopened = Store(path)
    fills = reopened.load_fills()
    sell = next(f for f in fills if f.side is Side.SELL)
    assert sell.entry_fee_usd == pytest.approx(0.80)

    win = cost_window_from_fills(fills)
    assert win.fees_usd == pytest.approx(2.40)
    assert win.gross_realized_pnl == pytest.approx(100.0)
    assert win.net_after_fees_slip == pytest.approx(97.60)
    assert win.net_after_fees_slip == pytest.approx(sell.realized_pnl_usd)


def test_costs_panel_adds_up_to_the_equity_it_sits_under(tmp_cfg):
    """SINCE SEED after fees + UNREALIZED after fees must equal flatten - seed.

    A green unit test can still leave a panel whose own rows do not reconcile.
    This is the accuracy check: the costs strip and the equity number are the
    same book. One open seat (buy fee spent, nothing closed) and one round trip.
    """
    from agent1.risk.engine import flatten_now

    seed = 5000.0
    broker = PaperBroker(tmp_cfg, cash=seed)
    tax = profile_from_cfg(tmp_cfg.tax)

    book = Book("ETH/USD", "kraken", bid=99.0, ask=101.0, ts=NOW)
    mark = Mark("ETH/USD", 100.0, ("kraken",), NOW)
    fee_in = 1.0 * 101.0 * tmp_cfg.fee_rate()
    seat = Position("ETH/USD", Side.BUY, 1.0, 101.0, NOW, 101.0, "sma_trend", entry_fee=fee_in)
    buy = broker.execute(OrderIntent("ETH/USD", Side.BUY, 1.0, "in", "sma_trend"), book, mark, NOW, seat)

    later = NOW + timedelta(days=2)
    later_book = Book("ETH/USD", "kraken", bid=120.0, ask=122.0, ts=later)
    later_mark = Mark("ETH/USD", 121.0, ("kraken",), later)
    positions = broker.positions()

    strip = costs_strip(
        fills=(buy,),
        positions=positions,
        marks={"ETH/USD": later_mark},
        now=later,
        cfg=tmp_cfg,
        tax_profile=tax,
        books={"ETH/USD": later_book},
    )
    flat = flatten_now(
        positions,
        {"ETH/USD": later_mark},
        broker.cash(),
        tmp_cfg.slip_rate(),
        tmp_cfg.fee_rate(),
        books={"ETH/USD": later_book},
    )
    shown = strip.since_seed.net_after_fees_slip + strip.unrealized.net_after_fees_slip
    assert shown == pytest.approx(flat.equity - seed, abs=0.02)
    for w in (strip.today, strip.since_seed, strip.unrealized):
        assert w.net_after_fees_slip == pytest.approx(w.gross_realized_pnl - w.fees_usd)


def test_unrealized_exit_uses_bid_not_mid_slip(tmp_cfg):
    """Seated name, mid 100, bid 90: unrealized exit is the bid, not mid*(1-slip)."""
    from agent1.treasury.policy import unrealized_exit_cost

    pos = Position("ETH/USD", Side.BUY, 1.0, 80.0, NOW, 80.0, "sma_trend", entry_fee=0.0)
    mark = Mark("ETH/USD", 100.0, ("kraken",), NOW)
    book = Book("ETH/USD", "kraken", bid=90.0, ask=110.0, ts=NOW)
    mid_slip_px = 100.0 * (1.0 - tmp_cfg.slip_rate())
    assert mid_slip_px != 90.0
    win = unrealized_exit_cost(
        (pos,),
        {"ETH/USD": mark},
        NOW,
        tmp_cfg,
        profile_from_cfg(tmp_cfg.tax),
        books={"ETH/USD": book},
    )
    assert win.slip_usd == pytest.approx(10.0)  # qty * (mid 100 - exit 90)
    assert win.gross_realized_pnl == pytest.approx(10.0)  # qty * (90 - 80)
    assert win.fees_usd == pytest.approx(90.0 * tmp_cfg.fee_rate())
    from agent1.risk.engine import conservative_sell_px, flatten_now

    assert conservative_sell_px(mark, book, tmp_cfg.slip_rate()) == 90.0
    flat = flatten_now(
        (pos,),
        {"ETH/USD": mark},
        0.0,
        tmp_cfg.slip_rate(),
        tmp_cfg.fee_rate(),
        books={"ETH/USD": book},
    )
    assert flat.equity == pytest.approx(90.0 * (1.0 - tmp_cfg.fee_rate()))
    assert flat.equity == pytest.approx(win.net_after_fees_slip + 80.0)


def test_treasury_cli_has_no_withdraw_command():
    p = _parser()
    names = set(p._subparsers._group_actions[0].choices.keys())  # type: ignore[attr-defined]
    assert names == {"deposit", "sweep", "unfund", "status"}
    assert "withdraw" not in names
    assert "transfer" not in names


def test_allow_withdraw_is_false(tmp_cfg):
    assert tmp_cfg.treasury.allow_withdraw is False
    assert tmp_cfg.treasury.venue == "kraken"


def test_withdraw_permission_keys_rejected():
    policy = KrakenKeyPolicy(allow_withdraw=False)
    with pytest.raises(Exception):
        assert_trade_only_keys("query,trade,withdraw", policy)
    with pytest.raises(Exception):
        assert_trade_only_keys("transfer", policy)
    assert_trade_only_keys("query,trade", policy)  # ok


def test_no_withdraw_methods_on_surfaces():
    banned = ("withdraw", "transfer", "create_order")
    surfaces = (
        LiveBroker,
        PaperBroker,
        UnavailableKrakenAccount,
        FakeKrakenAccount,
    )
    for cls in surfaces:
        names = {n.lower() for n in dir(cls) if not n.startswith("_")}
        for bad in banned:
            assert bad not in names, f"{cls.__name__} must not expose {bad}"
    # Source files: no def withdraw / def transfer / def create_order
    root = Path(__file__).resolve().parent.parent / "agent1"
    for rel in (
        "treasury/__init__.py",
        "treasury/__main__.py",
        "treasury/policy.py",
        "exchange/kraken_account.py",
        "broker/live.py",
        "broker/paper.py",
        "broker/base.py",
    ):
        src = (root / rel).read_text(encoding="utf-8")
        for bad in banned:
            assert f"def {bad}" not in src, f"{rel} defines {bad}"


def test_desk_exposes_rolling_costs_and_treasury():
    html = Path(__file__).resolve().parent.parent.joinpath("agent1/static/desk.html").read_text(encoding="utf-8")
    assert "COSTS" in html
    assert "TODAY" in html
    assert "SINCE SEED" in html
    assert "UNREALIZED" in html
    assert "SWEEPABLE" in html
    assert "ALLOCATED" in html
    assert "NEXT RUNG" in html
    assert "BANKED" in html
    js = Path(__file__).resolve().parent.parent.joinpath("agent1/static/desk.js").read_text(encoding="utf-8")
    assert "since_seed" in js
    assert "cost_fee_usd" in js
    assert "if_live_tax_usd" in js
