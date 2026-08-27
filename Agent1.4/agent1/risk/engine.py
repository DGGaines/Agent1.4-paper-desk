"""Risk rules. Refuses to eat the reserve, chase after a red day, or enter blind."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Mapping, Sequence

from agent1.config import Config
from agent1.market.candles import timeframe_delta
from agent1.market.universe import book_refuse_reason, is_sellable_spot, REASON_NOT_SELLABLE
from agent1.money import round_usd
from agent1.strategy import donchian_breakout
from agent1.types import (
    Bar,
    Book,
    CapitalMode,
    CapitalState,
    DayState,
    ExitReason,
    ExitTrigger,
    Fill,
    FlattenNowEquity,
    Mark,
    PairLock,
    Position,
    RegimeName,
    RiskVerdict,
    Side,
    Signal,
)


def conservative_sell_px(mark: Mark, book: Book | None, slip_rate: float) -> float:
    """Price you can actually sell at. Bid if the book is real, else mid*(1-slip).

    Same number PaperBroker uses on a SELL. Flatten-now and Donchian/SMA200
    exits must use this, not mid — mid is a money lie when the bid has already gone through.
    """
    if book is not None and book.bid > 0 and book.ask > 0 and book.ask >= book.bid:
        return book.bid
    return mark.mid * (1.0 - slip_rate)


REASON_SALE_EATEN = "sale eaten by slip/fee — hold"


def net_sale_usd(pos: Position, sell_px: float, fee_rate: float) -> float:
    """Net USD after the sell fee and cost basis (qty*entry + entry_fee).

    Tax is deliberately not in here. Holding does not avoid tax, it defers it and
    charges you market risk for the wait — so an if-live estimate is never a
    reason to refuse an exit. Fees and slip are cash that actually leaves, and
    they are. Stops ignore this number entirely.
    """
    proceeds = round_usd(pos.qty * sell_px)
    sell_fee = round_usd(proceeds * fee_rate)
    basis = round_usd(pos.qty * pos.entry_price + pos.entry_fee)
    return round_usd(proceeds - sell_fee - basis)


def flatten_now(
    positions: Sequence[Position],
    marks: Mapping[str, Mark],
    cash: float,
    slip_rate: float = 0.0,
    fee_rate: float = 0.0,
    books: Mapping[str, Book] | None = None,
) -> FlattenNowEquity:
    """Conservative mark-to-market: qty * sell_px * (1-fee). Unmarked seats = $0.

    An omitted seat is not guessed and not replaced by last week's equity.
    That $0 haircut is the honest incomplete book: equity cannot look healthier
    than cash plus the seats we can actually sell. complete=False blocks buys.
    sell_px is the bid when a Book is available, else mid*(1-slip). Same price
    check_exit uses. Does not subtract if-live tax — tax is not a same-day cash
    event. Halt uses this number.
    """
    omitted: list[str] = []
    equity = cash
    books = books or {}
    for pos in positions:
        mark = marks.get(pos.symbol)
        if mark is None:
            omitted.append(pos.symbol)
            continue
        exit_px = conservative_sell_px(mark, books.get(pos.symbol), slip_rate)
        proceeds = round_usd(pos.qty * exit_px)
        fee = round_usd(proceeds * fee_rate)
        equity += proceeds - fee
    return FlattenNowEquity(
        equity=round_usd(equity),
        cash=cash,
        omitted_symbols=tuple(omitted),
        complete=len(omitted) == 0,
    )


def assess_capital(
    flat: FlattenNowEquity,
    starting: float,
    yesterday_lost: bool,
    cfg: Config,
) -> CapitalState:
    ratio = flat.equity / starting if starting > 0 else 1.0
    preserve = ratio < cfg.preserve.equity_pct
    if preserve:
        reason = (
            f"flatten-now ${flat.equity:,.2f} is {ratio:.1%} of ${starting:,.2f} start "
            f"(below {cfg.preserve.equity_pct:.0%}). Capital-preservation mode: "
            f"max {cfg.preserve.max_entries} new entries/bar, half slot. "
            f"This is not a daily halt — exits still run."
        )
    else:
        reason = (
            f"flatten-now ${flat.equity:,.2f} is {ratio:.1%} of ${starting:,.2f} start. "
            f"Normal book: reserve {cfg.account.cash_reserve_pct:.0%} stays untouched."
        )
    if yesterday_lost:
        reason += " Yesterday was a losing day — risk stays tight, no recovery chase."
    if not flat.complete:
        reason += f" Marks omitted for {flat.omitted_symbols} — no new entries this step."
    return CapitalState(
        mode=CapitalMode.PRESERVE if preserve else CapitalMode.NORMAL,
        flatten_equity=flat.equity,
        starting_equity=starting,
        ratio=ratio,
        reason=reason,
    )


def slot_usd(equity: float, cfg: Config, preserve: bool) -> float:
    """Equal-slot size. Never spends the cash reserve. Half slot in preservation."""
    usable = equity * (1.0 - cfg.account.cash_reserve_pct)
    if cfg.account.seats <= 0:
        return 0.0
    raw = min(
        usable / float(cfg.account.seats),
        cfg.account.seat_cap_usd,
        equity * cfg.account.max_position_pct,
    )
    if preserve:
        raw *= cfg.preserve.slot_mult
    return max(0.0, raw)


def cash_after_reserve(cash: float, equity: float, cfg: Config) -> float:
    reserved = equity * cfg.account.cash_reserve_pct
    return max(0.0, cash - reserved)


def worst_buy_unit(book: Book | None, mark: Mark, slip_rate: float, fee_rate: float) -> float:
    """Cash to buy 1 qty at the worst fill: ask, or mid*(1+slip) if no book, plus fee."""
    if book is not None and book.bid > 0 and book.ask > 0 and book.ask >= book.bid:
        px = book.ask
    else:
        px = mark.mid * (1.0 + slip_rate)
    return px * (1.0 + fee_rate)


def max_hold_warning(pos: Position, now: datetime, cfg: Config) -> str | None:
    """Journal-only. A time-exit taxes winners; never a hard sell."""
    hold_h = (now - pos.entry_time).total_seconds() / 3600.0
    if hold_h >= cfg.risk.max_hold_hours:
        return (
            f"max-hold {cfg.risk.max_hold_hours:.0f}h reached ({hold_h:.1f}h) "
            "— journal warning, not a sell"
        )
    return None


def check_exit(
    pos: Position,
    mark: Mark,
    now: datetime,
    bars: Sequence[Bar],
    cfg: Config,
    book: Book | None = None,
) -> ExitReason:
    """Donchian 10-bar low or SMA200 flatten on CLOSED bars only. No 4-3-6.

    A forming daily candle is tape, not a close. A profit-sell still refuses
    if net_sale_usd <= 0 — the fees eat it. A flatten that is already a loss vs
    basis still sells (protection / flat). max_hold is never a hard exit
    (SKIP/journal only). Tax is not part of this decision.
    """
    closed = tuple(b for b in bars if getattr(b, "closed", True))
    px = conservative_sell_px(mark, book, cfg.slip_rate())
    net = net_sale_usd(pos, px, cfg.fee_rate())
    gross_green = px > pos.entry_price

    def _costed(msg: str, trigger: ExitTrigger) -> ExitReason:
        if gross_green and net <= 0.0:
            return ExitReason(False, REASON_SALE_EATEN)
        return ExitReason(True, msg, trigger)

    if donchian_breakout.should_flatten_sma200(closed, cfg):
        return _costed("SMA200: close under SMA200 — flatten", ExitTrigger.SMA200)
    if cfg.strategy.exit_kind == "atr_trail":
        if donchian_breakout.should_exit_atr_trail(pos, closed, cfg):
            return _costed(
                f"ATR trail: close under high_water − {cfg.strategy.atr_trail_mult:g}×ATR",
                ExitTrigger.ATR_TRAIL,
            )
    elif donchian_breakout.should_exit_signal(closed, cfg):
        return _costed("Donchian: close under prior 10-bar low", ExitTrigger.DONCHIAN)
    return ExitReason(False, "hold")


def _tf_step(timeframe: str) -> timedelta:
    """One parser for the whole book: agent1.market.candles.timeframe_delta.

    This used to be a second copy that quietly answered "1 hour" to anything it
    did not understand, while the candle code raised on the same string. Two
    parsers meant a typo in the config could put the pair lock on a different
    clock than the bars. Config validation rejects a bad timeframe at load, so
    reaching the raise here means something built one at runtime.
    """
    return timeframe_delta(timeframe)


def next_candle_close(now: datetime, timeframe: str, n: int) -> datetime:
    """Round up to the next closed-candle boundary, then add n-1 candles (Freqtrade-style)."""
    utc = now.astimezone(timezone.utc)
    step = _tf_step(timeframe)
    # Floor to current bucket, then advance one (the lock lasts until the next close).
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    elapsed = utc - epoch
    bucket = elapsed // step
    floored = epoch + bucket * step
    until = floored + step * max(1, n)
    if until <= utc:
        until += step
    return until


def lock_after_exit(
    symbol: str,
    now: datetime,
    cfg: Config,
    reason: str,
    signal_close: datetime | None = None,
    *,
    stop_or_loss: bool = False,
) -> PairLock:
    """Lock after every exit. A loss sits 12 candles; a green winner stays short."""
    n = cfg.risk.pair_lock_after_stop_candles if stop_or_loss else cfg.risk.pair_lock_candles
    n = max(1, n)
    until = next_candle_close(now, cfg.timeframe, n)
    if signal_close is not None and until <= signal_close:
        until = next_candle_close(signal_close, cfg.timeframe, n)
        if until <= signal_close:
            until = signal_close + timedelta(hours=1)
    if signal_close is not None and until <= signal_close:
        until = signal_close + timedelta(seconds=1)
    until_s = until.astimezone(timezone.utc).isoformat()
    return PairLock(
        symbol=symbol,
        until=until,
        reason=f"{reason} — locked until {until_s}",
    )


def pair_is_locked(symbol: str, locks: Sequence[PairLock], now: datetime) -> PairLock | None:
    for lock in locks:
        if lock.symbol == symbol and lock.until > now:
            return lock
    return None


def roll_day(prev: DayState | None, now: datetime, flatten_equity: float, starting: float, complete: bool = True) -> DayState:
    """UTC day. A halt does not carry. A losing yesterday does not loosen today's rules."""
    utc_date = now.astimezone(timezone.utc).date().isoformat()
    if prev is None or prev.utc_date != utc_date:
        yesterday_lost = False
        if prev is not None and prev.utc_date != utc_date:
            yesterday_lost = prev.day_pnl < 0.0
        if complete:
            start = flatten_equity
        elif prev is not None:
            start = prev.start_equity + prev.day_pnl
        else:
            start = starting
        return DayState(
            utc_date=utc_date,
            start_equity=start,
            halted=False,
            trades_today=0,
            yesterday_lost=yesterday_lost,
            day_pnl=0.0,
        )
    if not complete:
        # A seat with no mark counts $0 in flatten. The halt already refuses to
        # act on that number — the day line must not publish it either, or one
        # missing print shows a fake red day and latches yesterday_lost, which
        # tightens tomorrow's entry cap for no reason.
        return prev
    day_pnl = flatten_equity - prev.start_equity
    return DayState(
        utc_date=prev.utc_date,
        start_equity=prev.start_equity,
        halted=prev.halted,
        trades_today=prev.trades_today,
        yesterday_lost=prev.yesterday_lost,
        day_pnl=day_pnl,
    )


def apply_daily_halt(day: DayState, flatten_equity: float, cfg: Config, complete: bool = True) -> DayState:
    if not complete:
        return day
    threshold = day.start_equity * (1.0 - cfg.risk.daily_halt_pct)
    halted = day.halted or flatten_equity <= threshold
    return DayState(
        utc_date=day.utc_date,
        start_equity=day.start_equity,
        halted=halted,
        trades_today=day.trades_today,
        yesterday_lost=day.yesterday_lost,
        day_pnl=flatten_equity - day.start_equity,
    )


def bump_trades(day: DayState, n: int) -> DayState:
    return DayState(
        utc_date=day.utc_date,
        start_equity=day.start_equity,
        halted=day.halted,
        trades_today=day.trades_today + n,
        yesterday_lost=day.yesterday_lost,
        day_pnl=day.day_pnl,
    )


def bar_bucket_start(ts: datetime, timeframe: str = "1d") -> datetime:
    """Floor ts to the closed-bar bucket (same arithmetic as next_candle_close)."""
    utc = ts.astimezone(timezone.utc) if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    step = _tf_step(timeframe)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    return epoch + (utc - epoch) // step * step


def bar_entry_cap(cfg: Config, mode: CapitalMode, yesterday_lost: bool) -> int:
    """How many new seats this bar may still open. One definition, two readers.

    can_enter enforces it; the loop needs the same number to know whether a
    refusal is "never on this candle" or merely "not right now", so it must not
    be a second copy that can drift.
    """
    max_bar = cfg.risk.max_new_entries_per_bar
    if mode == CapitalMode.PRESERVE:
        max_bar = min(max_bar, cfg.preserve.max_entries)
    if yesterday_lost:
        # Shipped cap is 1/bar. A red day stays 1, not a restatement of 2.
        max_bar = min(max_bar, 1)
    return max_bar


def count_entries_this_bar(
    fills: Sequence[Fill],
    now: datetime,
    timeframe: str = "1d",
) -> int:
    """Paper BUY fills whose entry time falls in the current closed-bar bucket."""
    bucket = bar_bucket_start(now, timeframe)
    n = 0
    for f in fills:
        if f.side != Side.BUY:
            continue
        if not f.paper:
            continue
        if bar_bucket_start(f.ts, timeframe) == bucket:
            n += 1
    return n


def deep_stop_floor(cfg: Config, allocated: float | None) -> float | None:
    """Equity at or below this stops the book until a human looks.

    Deliberately a one-way door, measured off the trading pile. The rolling sit
    window cannot see a slow grind — its reference drifts down with the book —
    so this is the only line that does.
    """
    if allocated is None or allocated <= 0:
        return None
    return float(allocated) * (1.0 - cfg.risk.deep_stop_pct)


def sit_window_start(cfg: Config, now: datetime, money_moved_at: datetime | None) -> datetime:
    """Earliest equity tick the sit line may look at.

    Money moving in or out (deposit, sweep, bank, rung keep) makes older equity
    rows incomparable to today's, so the window restarts at that moment.
    """
    since = now - timedelta(days=cfg.risk.sit_window_days)
    if money_moved_at is not None and money_moved_at > since:
        return money_moved_at
    return since


def sit_floor(cfg: Config, window_peak: float | None) -> float | None:
    """Equity at or below this means no new seats.

    The reference is the high of a rolling window, never an all-time peak. An
    all-time peak cannot be climbed back to without trading, so it locks the
    book shut forever on the first drawdown past the line.
    """
    if window_peak is None or window_peak <= 0:
        return None
    return float(window_peak) * (1.0 - cfg.risk.sit_drawdown_pct)


def can_enter(
    *,
    signal: Signal,
    cfg: Config,
    day: DayState,
    capital: CapitalState,
    flat: FlattenNowEquity,
    positions: Sequence[Position],
    locks: Sequence[PairLock],
    now: datetime,
    btc_regime: RegimeName,
    kraken_listed: bool,
    entries_this_bar: int,
    open_seats: int,
    allocated: float | None = None,
    window_peak: float | None = None,
    mark: Mark | None = None,
    book: Book | None = None,
    pair_regime: RegimeName | None = None,
    atr_pct: float | None = None,
    jailed: bool = False,
) -> RiskVerdict:
    mode = capital.mode
    if signal.side != Side.BUY:
        return RiskVerdict(False, "not a buy", 0.0, mode)
    if jailed:
        return RiskVerdict(False, "crypto jail — no Kraken sell", 0.0, mode)
    if btc_regime == RegimeName.RISK_OFF:
        return RiskVerdict(False, "RISK_OFF — no new entries", 0.0, mode)
    name_reg = pair_regime if pair_regime is not None else btc_regime
    if cfg.risk.require_trend_to_enter and name_reg != RegimeName.TREND:
        return RiskVerdict(
            False,
            f"{name_reg.value.upper()} — TREND-only entries, sit this name out",
            0.0,
            mode,
        )
    if not flat.complete:
        return RiskVerdict(False, f"marks omitted for {flat.omitted_symbols} — no new entries", 0.0, mode)
    if day.halted:
        return RiskVerdict(False, "daily halt — no new entries", 0.0, mode)
    hard = deep_stop_floor(cfg, allocated)
    if hard is not None and flat.complete and flat.equity <= hard + 1e-9:
        return RiskVerdict(
            False,
            f"down {cfg.risk.deep_stop_pct:.0%} off the trading pile — "
            "stopped, this book needs a human",
            0.0,
            mode,
        )
    floor = sit_floor(cfg, window_peak)
    if floor is not None and flat.complete and flat.equity <= floor + 1e-9:
        return RiskVerdict(
            False,
            f"drawdown {cfg.risk.sit_drawdown_pct:.0%} off the "
            f"{cfg.risk.sit_window_days}-day high — sit until it climbs back",
            0.0,
            mode,
        )
    if any(p.symbol == signal.symbol for p in positions):
        return RiskVerdict(False, "already seated — no add-on", 0.0, mode)
    sig_base = signal.symbol.split("/")[0].split(":")[0]
    if any(p.symbol.split("/")[0].split(":")[0] == sig_base for p in positions):
        return RiskVerdict(False, "already seated — no add-on", 0.0, mode)
    locked = pair_is_locked(signal.symbol, locks, now)
    if locked is not None:
        return RiskVerdict(False, f"pair locked until {locked.until.isoformat()} ({locked.reason})", 0.0, mode)
    max_bar = bar_entry_cap(cfg, mode, day.yesterday_lost)
    if entries_this_bar >= max_bar:
        return RiskVerdict(
            False,
            f"this bar already seated {entries_this_bar} — one rip does not get seven tickets",
            0.0,
            mode,
        )
    if day.trades_today >= cfg.risk.max_trades_per_day:
        return RiskVerdict(False, f"daily trade cap {cfg.risk.max_trades_per_day} reached", 0.0, mode)
    if cfg.universe.kraken_required_for_entry and not kraken_listed:
        return RiskVerdict(False, "Kraken does not list this pair — no entry (live rehearsal)", 0.0, mode)
    if not is_sellable_spot(signal.symbol, cfg.universe.quote_fallback):
        return RiskVerdict(False, REASON_NOT_SELLABLE, 0.0, mode)
    n_venues = 0 if mark is None else len(tuple(dict.fromkeys(mark.venues)))
    if mark is None or n_venues < cfg.universe.min_venues:
        return RiskVerdict(
            False,
            f"need {cfg.universe.min_venues} venues, have {n_venues}",
            0.0,
            mode,
        )
    if open_seats <= 0:
        return RiskVerdict(False, "no free seats", 0.0, mode)
    allocated_now = capital.starting_equity if allocated is None else allocated
    deposit_delta = max(0.0, allocated_now - capital.starting_equity)
    sizing_equity = flat.equity - deposit_delta
    spendable_cash = flat.cash - deposit_delta
    size = slot_usd(sizing_equity, cfg, mode == CapitalMode.PRESERVE)
    target = cfg.account.target_atr_pct
    if target > 0 and atr_pct is not None and atr_pct > 0:
        size = min(size, cfg.account.seat_cap_usd * (target / atr_pct))
    if size < cfg.account.min_notional:
        return RiskVerdict(False, f"slot ${size:.2f} below min notional ${cfg.account.min_notional:.2f}", 0.0, mode)
    spendable = cash_after_reserve(spendable_cash, sizing_equity, cfg)
    if spendable < cfg.account.min_notional:
        return RiskVerdict(False, "cash reserve would be spent — refuse", 0.0, mode)
    # No book / no Kraken bid = cannot sell later = no buy. Do not size on mid+slip.
    bid_refuse = book_refuse_reason(book)
    if bid_refuse is not None:
        return RiskVerdict(False, bid_refuse, 0.0, mode)
    mid = (book.bid + book.ask) / 2.0
    spread_bps = (book.ask - book.bid) / mid * 10_000.0
    cap = cfg.fill.max_spread_bps
    if spread_bps > cap + 1e-9:
        return RiskVerdict(
            False,
            f"spread {spread_bps:.0f} bps > {cap:.0f} bps — fee mill, no seat",
            0.0,
            mode,
        )
    # Size the cash budget against worst-case fill (Kraken ask+fee), never mid.
    unit = worst_buy_unit(book, mark, cfg.slip_rate(), cfg.fee_rate())
    if unit <= 0:
        return RiskVerdict(False, "unusable worst-case fill for sizing", 0.0, mode)
    size = min(size, spendable)
    return RiskVerdict(True, f"sized ${size:.2f} ({mode.value})", size, mode)
