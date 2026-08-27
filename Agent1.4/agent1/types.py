"""Frozen value types. Every fan-out is a named dataclass, never a tuple."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Mapping


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


class RegimeName(str, Enum):
    RISK_OFF = "risk_off"
    TREND = "trend"
    RANGE = "range"
    SQUEEZE = "squeeze"


class Action(str, Enum):
    BUY = "buy"
    SELL = "sell"
    HOLD = "hold"
    SKIP = "skip"


class TreasuryKind(str, Enum):
    SEED = "seed"
    DEPOSIT = "deposit"
    SWEEP = "sweep"
    UNFUND = "unfund"
    BANK = "bank"
    RUNG_KEEP = "rung_keep"


class Holding(str, Enum):
    SHORT = "short"
    LONG = "long"


@dataclass(frozen=True)
class Bar:
    symbol: str
    timeframe: str
    open_time: datetime
    close_time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    closed: bool


@dataclass(frozen=True)
class Book:
    symbol: str
    venue: str
    bid: float
    ask: float
    ts: datetime


@dataclass(frozen=True)
class Mark:
    symbol: str
    mid: float
    venues: tuple[str, ...]
    ts: datetime


@dataclass(frozen=True)
class Funding:
    symbol: str
    venue: str
    rate: float
    ts: datetime


@dataclass(frozen=True)
class Regime:
    name: RegimeName
    reason: str
    adx: float
    btc_below_sma50_4h: bool
    btc_day_change_pct: float
    squeeze: bool
    extreme_funding: bool
    funding_note: str


@dataclass(frozen=True)
class Signal:
    """Strategy proposal. side is None when the strategy has nothing to do."""

    symbol: str
    side: Side | None
    reason: str
    strategy: str
    strength: float


@dataclass(frozen=True)
class MarketSnapshot:
    marks: Mapping[str, Mark]
    books: Mapping[str, Book]
    funding: tuple[Funding, ...]
    btc_4h_bars: tuple[Bar, ...]
    bars: Mapping[str, tuple[Bar, ...]]
    bars_4h: Mapping[str, tuple[Bar, ...]]
    as_of: datetime


@dataclass(frozen=True)
class Position:
    symbol: str
    side: Side
    qty: float
    entry_price: float
    entry_time: datetime
    high_water: float
    strategy: str
    entry_fee: float = 0.0
    low_water: float = 0.0


@dataclass(frozen=True)
class Fill:
    """One paper ticket. A hostile reviewer can reconstruct net cash from this row."""

    symbol: str
    side: Side
    qty: float
    price: float
    fee: float
    ts: datetime
    reason: str
    order_id: str
    proceeds_usd: float = 0.0
    cost_basis_usd: float = 0.0
    fee_usd: float = 0.0
    slip_vs_mid_usd: float = 0.0
    realized_pnl_usd: float = 0.0
    if_live_tax_usd: float = 0.0
    hold_seconds: float = 0.0
    holding: str = "short"
    paper: bool = True
    mae_usd: float = 0.0
    mfe_usd: float = 0.0
    mae_pct: float = 0.0
    mfe_pct: float = 0.0
    entry_fee_usd: float = 0.0


@dataclass(frozen=True)
class OrderIntent:
    symbol: str
    side: Side
    qty: float
    reason: str
    strategy: str


@dataclass(frozen=True)
class ScanTick:
    as_of: datetime
    n_marks: int
    n_signals: int
    n_entries: int
    n_exits: int
    regime: RegimeName
    halted: bool
    preserve: bool
    venues_alive: tuple[str, ...]
    universe_n: int


@dataclass(frozen=True)
class Decision:
    as_of: datetime
    symbol: str
    regime: RegimeName
    strategy: str
    action: Action
    reason: str
    details: str


@dataclass(frozen=True)
class CandleKey:
    symbol: str
    timeframe: str
    close_time: datetime


@dataclass(frozen=True)
class FlattenNowEquity:
    """Halt/sizing equity. Seats without a mark are omitted, never guessed."""

    equity: float
    cash: float
    omitted_symbols: tuple[str, ...]
    complete: bool


@dataclass(frozen=True)
class StrategyResult:
    signal: Signal
    decision: Decision
    regime: Regime


@dataclass(frozen=True)
class PairLock:
    symbol: str
    until: datetime
    reason: str


@dataclass(frozen=True)
class DayState:
    utc_date: str
    start_equity: float
    halted: bool
    trades_today: int
    yesterday_lost: bool
    day_pnl: float


class CapitalMode(str, Enum):
    """str Enum. Not a dataclass — dataclass __eq__ made NORMAL == PRESERVE."""

    NORMAL = "normal"
    PRESERVE = "preserve"


@dataclass(frozen=True)
class CapitalState:
    mode: CapitalMode
    flatten_equity: float
    starting_equity: float
    ratio: float
    reason: str


@dataclass(frozen=True)
class RiskVerdict:
    allowed: bool
    reason: str
    size_usd: float
    capital_mode: CapitalMode


class ExitTrigger(str, Enum):
    """Which rule fired. Control flow reads this, never the sentence.

    The loop used to decide whether an exit was protection or strategy by
    testing whether the reason text began with "Donchian". Rewording a message
    would have silently moved the Donchian exit into the protection phase,
    which runs before the halt recheck instead of after it. The words are for
    the human; this field is for the machine.
    """

    NONE = "none"
    SMA200 = "sma200"
    ATR_TRAIL = "atr_trail"
    DONCHIAN = "donchian"


@dataclass(frozen=True)
class ExitReason:
    should_exit: bool
    reason: str
    trigger: ExitTrigger = ExitTrigger.NONE

    @property
    def is_protection(self) -> bool:
        """SMA200 and the ATR trail are protection. Donchian is the strategy."""
        return self.trigger in (ExitTrigger.SMA200, ExitTrigger.ATR_TRAIL)


@dataclass(frozen=True)
class RankedCandidate:
    """One evaluated close, ranked for entry. Never a bare 4-tuple."""

    strength: float
    signal: "Signal"
    decision: "Decision"
    candle_key: CandleKey | None


@dataclass(frozen=True)
class TickCommit:
    """One atomic persist unit. Store writes this before the journal may see it."""

    as_of: datetime
    fills: tuple[Fill, ...]
    positions: tuple[Position, ...]
    decisions: tuple[Decision, ...]
    candle_keys: tuple[CandleKey, ...]
    scan: ScanTick
    day: DayState
    cash: float
    pair_locks: tuple[PairLock, ...]
    capital: CapitalState
    heartbeat_ts: datetime


@dataclass(frozen=True)
class StepTrace:
    """Test-visible phase order. Production uses the same recorder."""

    phases: tuple[str, ...]
    exits: tuple[Fill, ...]
    entries: tuple[Fill, ...]
    decisions: tuple[Decision, ...]
    halted: bool
    omitted_marks: tuple[str, ...]
    preserve: bool


@dataclass(frozen=True)
class PublicProbeRow:
    venue: str
    symbol: str
    mid: float | None
    bid: float | None
    ask: float | None
    funding_rate: float | None
    note: str


@dataclass(frozen=True)
class WatchRow:
    symbol: str
    mid: float | None
    change_pct: float | None
    regime: str
    spark: tuple[float, ...]


@dataclass(frozen=True)
class VenueRow:
    name: str
    alive: bool
    blacklisted: bool
    btc: float | None = None
    price: float | None = None
    change_pct: float | None = None
    change_usd: float | None = None
    spark: tuple[float, ...] = ()
    source: str = ""
    quote: str = ""
    feed: str = ""
    feed_status: str = "down"
    as_of_unix: float = 0.0


@dataclass(frozen=True)
class SeatRow:
    symbol: str
    strategy: str
    entry: float
    mark: float | None
    pnl_pct: float | None
    hold_hours: float
    cost_fee_usd: float | None = None
    cost_spread_usd: float | None = None
    if_live_tax_usd: float | None = None
    venue: str = ""
    change_pct: float | None = None


@dataclass(frozen=True)
class TreasuryEvent:
    id: int
    ts: datetime
    kind: TreasuryKind
    amount: float
    ref: str
    note: str


@dataclass(frozen=True)
class TreasuryEventDraft:
    ts: datetime
    kind: TreasuryKind
    amount: float
    ref: str
    note: str


@dataclass(frozen=True)
class TreasurySnapshot:
    allocated: float
    cash: float
    reserve: float
    in_seats: float
    sweepable: float
    last_deposit: str
    last_sweep: str
    seed_only: bool
    banner: str
    reason: str
    if_live_tax_ytd: float
    withdraw_fee_usd: float
    banked: float = 0.0
    rung_progress: float = 0.0
    rung_goal: float = 1000.0
    rung_ready: bool = False
    rung_note: str = ""


@dataclass(frozen=True)
class CostWindow:
    """One time window of realized or estimated costs. Fees/slip are costs, not P&L."""

    fees_usd: float
    slip_usd: float
    if_live_tax_usd: float
    gross_realized_pnl: float
    net_after_fees_slip: float
    net_after_if_live_tax: float


@dataclass(frozen=True)
class CostsStrip:
    """Always-visible desk costs. Nothing hidden in a tab or tooltip."""

    today: CostWindow
    since_seed: CostWindow
    unrealized: CostWindow
    empty: bool
    empty_line: str
    law_line: str


@dataclass(frozen=True)
class DeskState:
    """Read model for the localhost desk. Never used to send orders."""

    instance: str
    mode: str
    as_of: str
    heartbeat_age_s: float
    flatten_equity: float
    cash: float
    starting_equity: float
    day_pnl: float
    day_pnl_pct: float
    halted: bool
    preserve: bool
    btc_regime: str
    btc_regime_reason: str
    equity_spark: tuple[float, ...]
    seats: tuple[SeatRow, ...]
    decisions: tuple[Decision, ...]
    venues_alive: tuple[str, ...]
    funding_note: str
    last_scan: str
    universe_n: int
    trades_today: int
    stale: bool
    preserve_reason: str
    watches: tuple[WatchRow, ...]
    venues: tuple[VenueRow, ...]
    funding_rate: float | None
    reserve_usd: float
    seats_total: int
    seats_open: int
    timeframe: str
    yesterday_lost: bool
    treasury: TreasurySnapshot
    costs: CostsStrip
    tickers: tuple[WatchRow, ...] = ()
    x_money: object | None = None
    ledger: object | None = None
    uptime_s: float = 0.0
    downtime_s: float = 0.0
    uptime_live: bool = True
    decisions_archived: int = 0
    crypto_jail: object | None = None
    flatten_complete: bool = True
    omitted_marks: tuple[str, ...] = ()
    window_peak: float = 0.0
    sit_floor: float = 0.0
    sit_window_days: int = 0
    deep_stop_floor: float = 0.0
