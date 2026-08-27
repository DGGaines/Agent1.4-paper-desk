"""Treasury: ledger + policy. The agent never withdraws and never holds keys that can."""

from __future__ import annotations

from datetime import datetime, timezone

from agent1.config import Config
from agent1.errors import TreasuryError
from agent1.journal import Journal
from agent1.lock import ProcessLock, lock_is_free
from agent1.persist import DurableRecorder
from agent1.store.sqlite import Store
from agent1.tax import load_tax_profile, net_tax_usd
from agent1.treasury.policy import (
    allocated_capital,
    banked_usd,
    cost_window_from_fills,
    costs_strip,
    rung_ready,
    snapshot,
    sweepable_usd,
    RUNG_BANK_USD,
    RUNG_KEEP_USD,
)
from agent1.types import (
    FlattenNowEquity,
    Mark,
    Position,
    TreasuryEvent,
    TreasuryEventDraft,
    TreasuryKind,
    TreasurySnapshot,
)

__all__ = [
    "allocated_capital",
    "apply_growth_rung_if_due",
    "apply_unapplied_events",
    "banked_usd",
    "cost_window_from_fills",
    "costs_strip",
    "deposit",
    "ensure_seed",
    "snapshot",
    "sweep",
    "sweepable_usd",
    "unfund",
]


def ensure_seed(store: Store, cfg: Config, now: datetime) -> TreasuryEvent | None:
    """First boot only. Synthetic paper bankroll so the week runs without a Kraken deposit."""
    if store.treasury_count() > 0:
        return None
    draft = TreasuryEventDraft(
        ts=now.astimezone(timezone.utc),
        kind=TreasuryKind.SEED,
        amount=cfg.account.starting_equity,
        ref="paper seed",
        note="synthetic paper bankroll — Kraken deposit is how this becomes real",
    )
    event = store.write_treasury(draft, cash_after=None, mark_applied=True)
    return event



def _commit_treasury(
    store: Store,
    cfg: Config,
    journal: Journal | None,
    draft: TreasuryEventDraft,
    cash_after: float | None,
    mark_applied: bool,
) -> TreasuryEvent:
    """SQLite first, then journal. DurableRecorder is the only write path when journaling."""
    if journal is None:
        return store.write_treasury(draft, cash_after, mark_applied)
    rec = DurableRecorder(store, journal, ProcessLock(cfg.lock_path()))
    return rec.persist_then_journal_treasury(draft, cash_after, mark_applied)


def apply_unapplied_events(store: Store, broker, cfg: Config) -> None:
    """Replay unapplied ledger rows. Cash + applied_id commit together.

    A crash mid-apply cannot leave cash updated with the id still old
    (that would double-apply on the next boot).
    """
    del cfg
    applied = int(store.meta("treasury_applied_id") or 0)
    pending = [e for e in store.load_treasury_events() if e.id > applied]
    if not pending:
        return
    cash = broker.cash()
    last_id = applied
    for e in pending:
        if e.kind is TreasuryKind.SEED:
            pass
        elif e.kind is TreasuryKind.DEPOSIT:
            cash += e.amount
        elif e.kind in (TreasuryKind.SWEEP, TreasuryKind.UNFUND, TreasuryKind.BANK):
            cash -= e.amount
        elif e.kind is TreasuryKind.RUNG_KEEP:
            pass
        last_id = e.id
    store.apply_treasury_cash(cash, last_id)
    broker.set_cash(cash)


def _effective_cash(store: Store, cfg: Config) -> float:
    cash = store.load_cash()
    if cash is not None:
        return cash
    return cfg.account.starting_equity


def _flatten(store: Store, cfg: Config, cash: float, marks: dict[str, Mark]) -> FlattenNowEquity:
    from agent1.risk.engine import flatten_now

    return flatten_now(
        store.load_positions(),
        marks,
        cash,
        slip_rate=cfg.slip_rate(),
        fee_rate=cfg.fee_rate(),
    )


def deposit(
    store: Store,
    cfg: Config,
    amount: float,
    ref: str,
    note: str,
    now: datetime,
    journal: Journal | None = None,
) -> TreasuryEvent:
    if amount <= 0:
        raise TreasuryError("deposit amount must be > 0")
    if not ref.strip():
        raise TreasuryError("deposit requires --ref (where the money came from)")
    ensure_seed(store, cfg, now)
    cash = _effective_cash(store, cfg) + amount
    draft = TreasuryEventDraft(
        ts=now.astimezone(timezone.utc),
        kind=TreasuryKind.DEPOSIT,
        amount=amount,
        ref=ref.strip(),
        note=note,
    )
    mark_applied = lock_is_free(cfg.lock_path())
    return _commit_treasury(
        store, cfg, journal, draft, cash if mark_applied else None, mark_applied
    )


def _current_sweepable(store: Store, cfg: Config, marks: dict[str, Mark]) -> tuple[float, FlattenNowEquity, float]:
    ensure_seed(store, cfg, datetime.now(timezone.utc))
    events = store.load_treasury_events()
    cash = _effective_cash(store, cfg)
    positions = store.load_positions()
    flat = _flatten(store, cfg, cash, marks)
    day = store.load_day()
    halted = bool(day.halted) if day is not None else False
    year = datetime.now(timezone.utc).year
    tax_ytd = net_tax_usd(*store.realized_by_holding(year), load_tax_profile(cfg))
    allocated = allocated_capital(events)
    if allocated <= 0:
        allocated = cfg.account.starting_equity
    sw = sweepable_usd(
        cash=cash,
        allocated=allocated,
        flatten_equity=flat.equity,
        complete=flat.complete,
        halted=halted,
        cash_reserve_pct=cfg.account.cash_reserve_pct,
        min_operating_cash=cfg.treasury.min_operating_cash,
        if_live_tax_ytd=tax_ytd,
        withdraw_fee_usd=cfg.treasury.kraken_withdraw_fee_usd,
    )
    return sw, flat, cash


def sweep(
    store: Store,
    cfg: Config,
    amount: float,
    ref: str,
    note: str,
    now: datetime,
    marks: dict[str, Mark] | None = None,
    journal: Journal | None = None,
) -> TreasuryEvent:
    if amount <= 0:
        raise TreasuryError("sweep amount must be > 0")
    if not ref.strip():
        raise TreasuryError("sweep requires --ref (where you withdrew on Kraken)")
    marks = marks or {}
    sw, flat, cash = _current_sweepable(store, cfg, marks)
    if amount > sw + 1e-9:
        raise TreasuryError(
            f"sweep ${amount:,.2f} exceeds sweepable ${sw:,.2f} "
            f"(flatten ${flat.equity:,.2f}, complete={flat.complete})"
        )
    new_cash = cash - amount
    draft = TreasuryEventDraft(
        ts=now.astimezone(timezone.utc),
        kind=TreasuryKind.SWEEP,
        amount=amount,
        ref=ref.strip(),
        note=note,
    )
    mark_applied = lock_is_free(cfg.lock_path())
    return _commit_treasury(
        store, cfg, journal, draft, new_cash if mark_applied else None, mark_applied
    )


def unfund(
    store: Store,
    cfg: Config,
    amount: float,
    ref: str,
    note: str,
    now: datetime,
    journal: Journal | None = None,
) -> TreasuryEvent:
    if amount <= 0:
        raise TreasuryError("unfund amount must be > 0")
    if not ref.strip():
        raise TreasuryError("unfund requires --ref")
    ensure_seed(store, cfg, now)
    positions = store.load_positions()
    if positions:
        raise TreasuryError("unfund refused: open seats — flatten first")
    events = store.load_treasury_events()
    allocated = allocated_capital(events)
    cash = _effective_cash(store, cfg)
    reserve = allocated * cfg.account.cash_reserve_pct
    if amount > allocated + 1e-9:
        raise TreasuryError(f"unfund ${amount:,.2f} exceeds allocated ${allocated:,.2f}")
    if amount > cash - reserve + 1e-9:
        raise TreasuryError(
            f"unfund ${amount:,.2f} would spend the cash reserve "
            f"(cash ${cash:,.2f}, reserve ${reserve:,.2f})"
        )
    draft = TreasuryEventDraft(
        ts=now.astimezone(timezone.utc),
        kind=TreasuryKind.UNFUND,
        amount=amount,
        ref=ref.strip(),
        note=note,
    )
    mark_applied = lock_is_free(cfg.lock_path())
    return _commit_treasury(
        store, cfg, journal, draft, (cash - amount) if mark_applied else None, mark_applied
    )


def apply_growth_rung_if_due(
    store: Store,
    cfg: Config,
    broker,
    flatten: FlattenNowEquity,
    now: datetime,
    recorder: DurableRecorder | None = None,
) -> bool:
    """One $1k split: $500 stays in the trading pile, $500 is banked.

    Call only on a new UTC day, before that day's halt baseline is set.
    Missing cash (money still in seats) waits. Playbook does not change.
    """
    events = store.load_treasury_events()
    allocated = allocated_capital(events)
    if allocated <= 0:
        allocated = cfg.account.starting_equity
    cash = broker.cash()
    day = store.load_day()
    halted = bool(day.halted) if day is not None else False
    if not rung_ready(
        flatten_equity=flatten.equity,
        allocated=allocated,
        cash=cash,
        complete=flatten.complete,
        halted=halted,
    ):
        last = events[-1] if events else None
        if (
            last is not None
            and last.kind is TreasuryKind.BANK
            and last.ref == "growth rung"
        ):
            keep_draft = TreasuryEventDraft(
                ts=now.astimezone(timezone.utc),
                kind=TreasuryKind.RUNG_KEEP,
                amount=RUNG_KEEP_USD,
                ref="growth rung",
                note="every $1k growth: $500 stays in the trading pile",
            )
            mark_applied = lock_is_free(cfg.lock_path())
            if recorder is not None:
                recorder.persist_then_journal_treasury(keep_draft, None, mark_applied)
            else:
                store.write_treasury(keep_draft, None, mark_applied)
            apply_unapplied_events(store, broker, cfg)
            return True
        return False
    ts = now.astimezone(timezone.utc)
    bank_draft = TreasuryEventDraft(
        ts=ts,
        kind=TreasuryKind.BANK,
        amount=RUNG_BANK_USD,
        ref="growth rung",
        note="every $1k growth: $500 banked, never traded",
    )
    keep_draft = TreasuryEventDraft(
        ts=ts,
        kind=TreasuryKind.RUNG_KEEP,
        amount=RUNG_KEEP_USD,
        ref="growth rung",
        note="every $1k growth: $500 stays in the trading pile",
    )
    mark_applied = lock_is_free(cfg.lock_path())
    bank_cash = (cash - RUNG_BANK_USD) if mark_applied else None
    if recorder is not None:
        recorder.persist_then_journal_treasury_pair(bank_draft, keep_draft, bank_cash, mark_applied)
    else:
        store.write_treasury_pair(bank_draft, keep_draft, bank_cash, mark_applied)
    apply_unapplied_events(store, broker, cfg)
    return True
