"""Treasury ledger policy. Allocated is the trading pile. Sweeps are profit-out.

Standing why: every $1,000 of growth, $500 stays in the trading pile and $500
is banked and never traded. Bigger book is earned. Donchian stays the hands.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Mapping, Sequence

from agent1.config import Config
from agent1.risk.engine import conservative_sell_px
from agent1.tax import TaxProfile, if_live_tax_usd
from agent1.types import (
    Book,
    CostWindow,
    CostsStrip,
    Fill,
    FlattenNowEquity,
    Mark,
    Position,
    Side,
    TreasuryEvent,
    TreasuryKind,
    TreasurySnapshot,
)

RUNG_USD = 1000.0
RUNG_KEEP_USD = 500.0
RUNG_BANK_USD = 500.0


def allocated_capital(events: Sequence[TreasuryEvent]) -> float:
    """seed + deposits + rung keeps − unfunds. Sweeps and banks do not lower principal."""
    total = 0.0
    for e in events:
        if e.kind in (TreasuryKind.SEED, TreasuryKind.DEPOSIT, TreasuryKind.RUNG_KEEP):
            total += e.amount
        elif e.kind is TreasuryKind.UNFUND:
            total -= e.amount
    return total


def banked_usd(events: Sequence[TreasuryEvent]) -> float:
    """Money taken off the trading pile. Never used for seats."""
    return sum(e.amount for e in events if e.kind is TreasuryKind.BANK)


def growth_usd(flatten_equity: float, allocated: float) -> float:
    return max(0.0, flatten_equity - allocated)


def rung_progress_usd(flatten_equity: float, allocated: float) -> float:
    return min(RUNG_USD, growth_usd(flatten_equity, allocated))


def rung_ready(
    *,
    flatten_equity: float,
    allocated: float,
    cash: float,
    complete: bool,
    halted: bool,
) -> bool:
    if halted or not complete:
        return False
    if growth_usd(flatten_equity, allocated) + 1e-9 < RUNG_USD:
        return False
    if cash + 1e-9 < RUNG_BANK_USD:
        return False
    return True


def rung_note(
    *,
    flatten_equity: float,
    allocated: float,
    cash: float,
    complete: bool,
    halted: bool,
) -> str:
    grew = growth_usd(flatten_equity, allocated)
    if halted:
        return "halt — next rung waits"
    if not complete:
        return "marks omitted — next rung waits"
    if grew + 1e-9 < RUNG_USD:
        return f"${grew:,.0f} of ${RUNG_USD:,.0f} toward the next rung"
    if cash + 1e-9 < RUNG_BANK_USD:
        return "rung earned — need $500 cash (seats still hold it)"
    return "rung ready — $500 stays in trading, $500 banked"


def sweepable_usd(
    *,
    cash: float,
    allocated: float,
    flatten_equity: float,
    complete: bool,
    halted: bool,
    cash_reserve_pct: float,
    min_operating_cash: float,
    if_live_tax_ytd: float,
    withdraw_fee_usd: float,
) -> float:
    """ONE formula. Never sweeps principal or open-seat cash.

    Gates (any one → 0): halted; omitted marks; flatten_equity ≤ allocated.

    raw = min(cash − allocated×cash_reserve_pct − min_operating_cash,
              flatten_equity − allocated)

    sweepable = max(0, raw − if_live_tax_ytd − withdraw_fee_usd)

    Open seats sit in flatten, not cash, so the cash leg cannot spend seated money.
    Halt equity does not subtract if-live tax (tax is not a same-day cash event).
    """
    if halted:
        return 0.0
    if not complete:
        return 0.0
    if flatten_equity <= allocated:
        return 0.0
    keep = allocated * cash_reserve_pct + min_operating_cash
    from_cash = cash - keep
    from_principal = flatten_equity - allocated
    raw = min(from_cash, from_principal)
    return max(0.0, raw - max(0.0, if_live_tax_ytd) - max(0.0, withdraw_fee_usd))


def in_seats_usd(positions: Sequence[Position], marks: Mapping[str, Mark]) -> float:
    total = 0.0
    for pos in positions:
        mark = marks.get(pos.symbol)
        if mark is None:
            continue
        total += pos.qty * mark.mid
    return total


def _fmt_event(e: TreasuryEvent | None) -> str:
    if e is None:
        return "—"
    when = e.ts.astimezone(timezone.utc).strftime("%Y-%m-%d")
    return f"{e.kind.value} ${e.amount:,.2f} · {e.ref} · {when}"


def last_of(events: Sequence[TreasuryEvent], kinds: set[TreasuryKind]) -> TreasuryEvent | None:
    found: TreasuryEvent | None = None
    for e in events:
        if e.kind in kinds:
            found = e
    return found


def snapshot(
    *,
    cfg: Config,
    events: Sequence[TreasuryEvent],
    cash: float,
    positions: Sequence[Position],
    marks: Mapping[str, Mark],
    flatten: FlattenNowEquity,
    halted: bool,
    if_live_tax_ytd: float,
) -> TreasurySnapshot:
    allocated = allocated_capital(events)
    if allocated <= 0.0:
        allocated = cfg.account.starting_equity
    reserve = allocated * cfg.account.cash_reserve_pct
    seated = in_seats_usd(positions, marks)
    banked = banked_usd(events)
    progress = rung_progress_usd(flatten.equity, allocated)
    ready = rung_ready(
        flatten_equity=flatten.equity,
        allocated=allocated,
        cash=cash,
        complete=flatten.complete,
        halted=halted,
    )
    note = rung_note(
        flatten_equity=flatten.equity,
        allocated=allocated,
        cash=cash,
        complete=flatten.complete,
        halted=halted,
    )
    sweepable = sweepable_usd(
        cash=cash,
        allocated=allocated,
        flatten_equity=flatten.equity,
        complete=flatten.complete,
        halted=halted,
        cash_reserve_pct=cfg.account.cash_reserve_pct,
        min_operating_cash=cfg.treasury.min_operating_cash,
        if_live_tax_ytd=if_live_tax_ytd,
        withdraw_fee_usd=cfg.treasury.kraken_withdraw_fee_usd,
    )
    has_deposit = any(e.kind is TreasuryKind.DEPOSIT for e in events)
    seed_only = not has_deposit
    banner = ""
    if seed_only:
        banner = (
            f"PAPER SEED ${cfg.account.starting_equity:,.0f} — "
            "Kraken deposit is how this becomes real"
        )
    last_dep = last_of(events, {TreasuryKind.SEED, TreasuryKind.DEPOSIT})
    last_swp = last_of(events, {TreasuryKind.SWEEP, TreasuryKind.BANK})
    reason = (
        f"sweepable ${sweepable:,.2f} after reserve, min-op, "
        f"if-live tax ${if_live_tax_ytd:,.2f}, "
        f"withdraw fee ${cfg.treasury.kraken_withdraw_fee_usd:,.2f}"
    )
    if not flatten.complete:
        reason = "marks omitted — sweepable $0"
    elif halted:
        reason = "daily halt — sweepable $0"
    elif note:
        reason = note
    return TreasurySnapshot(
        allocated=allocated,
        cash=cash,
        reserve=reserve,
        in_seats=seated,
        sweepable=sweepable,
        last_deposit=_fmt_event(last_dep),
        last_sweep=_fmt_event(last_swp),
        seed_only=seed_only,
        banner=banner,
        reason=reason,
        if_live_tax_ytd=if_live_tax_ytd,
        withdraw_fee_usd=cfg.treasury.kraken_withdraw_fee_usd,
        banked=banked,
        rung_progress=progress,
        rung_goal=RUNG_USD,
        rung_ready=ready,
        rung_note=note,
    )


def cost_window_from_fills(fills: Sequence[Fill]) -> CostWindow:
    """Rolling totals from stored fills. The three shown rows must reconcile.

    GROSS is the price move only: Σ_sells (proceeds − qty × entry_price). No fee inside it.
    FEES is every fee paid in the window, both sides — the cash that actually left.
    AFTER FEES = GROSS − FEES. A buy today with no sell is a real cost today, not $0.
    Slip is vs mid and already inside the fill price; it is a note, never subtracted twice.
    """
    fees = 0.0
    slip = 0.0
    tax = 0.0
    gross = 0.0
    for f in fills:
        fee = f.fee_usd if f.fee_usd else f.fee
        fees += fee
        slip += f.slip_vs_mid_usd
        if f.side is Side.SELL:
            tax += f.if_live_tax_usd
            proceeds = f.proceeds_usd if f.proceeds_usd else (f.qty * f.price)
            basis_no_fee = f.cost_basis_usd - f.entry_fee_usd
            if proceeds and basis_no_fee:
                gross += proceeds - basis_no_fee
            else:
                gross += f.realized_pnl_usd + fee + f.entry_fee_usd
    net_fs = gross - fees
    return CostWindow(
        fees_usd=fees,
        slip_usd=slip,
        if_live_tax_usd=tax,
        gross_realized_pnl=gross,
        net_after_fees_slip=net_fs,
        net_after_if_live_tax=net_fs - tax,
    )


def costs_strip(
    *,
    fills: Sequence[Fill],
    positions: Sequence[Position],
    marks: Mapping[str, Mark],
    now: datetime,
    cfg: Config,
    tax_profile: TaxProfile,
    books: Mapping[str, Book] | None = None,
) -> CostsStrip:
    utc_day = now.astimezone(timezone.utc).date().isoformat()
    today_fills = tuple(
        f for f in fills if f.ts.astimezone(timezone.utc).date().isoformat() == utc_day
    )
    unreal = unrealized_exit_cost(positions, marks, now, cfg, tax_profile, books=books)
    empty = len(fills) == 0 and len(positions) == 0
    bps = cfg.fees.taker_bps
    slip_bps = cfg.fill.slippage_bps
    st = tax_profile.federal_st_rate + tax_profile.ar_st_rate
    law_line = (
        f"{bps:.0f} bps in · {bps:.0f} bps out · {(bps * 2) / 100:.2f}% round trip · "
        f"slip {slip_bps:.0f} bps · if-live tax {st:.1%} short "
        f"({tax_profile.filing.upper()} {tax_profile.state}) · not a 1040"
    )
    return CostsStrip(
        today=cost_window_from_fills(today_fills),
        since_seed=cost_window_from_fills(fills),
        unrealized=unreal,
        empty=empty,
        empty_line="$0.00 fees · $0.00 spread · $0.00 if-live tax — no fills yet",
        law_line=law_line,
    )


def unrealized_exit_cost(
    positions: Sequence[Position],
    marks: Mapping[str, Mark],
    now: datetime,
    cfg: Config,
    tax_profile: TaxProfile,
    books: Mapping[str, Book] | None = None,
) -> CostWindow:
    """Estimated flatten-now ticket for open seats. Label: UNREALIZED — not owed yet.

    GROSS is the price move from entry. FEES is the exit fee still to pay — the entry
    fee already left cash and is counted in TODAY / SINCE SEED, so it is not charged
    twice here. AFTER FEES = GROSS − FEES. Tax is figured on the taxable gain, which
    does include the entry fee in basis.
    """
    fees = 0.0
    slip = 0.0
    tax = 0.0
    gross = 0.0
    slip_rate = cfg.slip_rate()
    fee_rate = cfg.fee_rate()
    for pos in positions:
        mark = marks.get(pos.symbol)
        if mark is None:
            continue
        book = None if books is None else books.get(pos.symbol)
        exit_px = conservative_sell_px(mark, book, slip_rate)
        proceeds = pos.qty * exit_px
        fee = proceeds * fee_rate
        slip_here = pos.qty * (mark.mid - exit_px)
        cost_basis = pos.qty * pos.entry_price + pos.entry_fee
        taxable = proceeds - fee - cost_basis
        hold_s = (now - pos.entry_time).total_seconds()
        fees += fee
        slip += slip_here
        gross += pos.qty * (exit_px - pos.entry_price)
        tax += if_live_tax_usd(taxable, hold_s, tax_profile)
    net_fs = gross - fees
    return CostWindow(
        fees_usd=fees,
        slip_usd=slip,
        if_live_tax_usd=tax,
        gross_realized_pnl=gross,
        net_after_fees_slip=net_fs,
        net_after_if_live_tax=net_fs - tax,
    )
