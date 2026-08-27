"""The loop. Risk exits before new entries. Hands-off: no prompts, no Telegram."""

from __future__ import annotations

import math
import time
from datetime import datetime, timezone
from typing import Callable

from agent1.broker.paper import buy_unit_cost, fill_price
from agent1.config import Config
from agent1.errors import (
    JailUnreadable,
    MarksIncomplete,
    OrderUnfilled,
    PersistError,
    VenueIOError,
)
from agent1.heartbeat import stamp_heartbeat
from agent1.jail import observe as observe_jail
from agent1.market.candles import as_candle_key
from agent1.market.universe import filter_universe
from agent1.money import floor_qty
from agent1.notify import Notifier
from agent1.persist import DurableRecorder
from agent1.risk.engine import (
    apply_daily_halt,
    assess_capital,
    bar_bucket_start,
    bar_entry_cap,
    bump_trades,
    can_enter,
    check_exit,
    lock_after_exit,
    max_hold_warning,
    roll_day,
    sit_window_start,
)
from agent1.strategy import engine as strategy_engine
from agent1.strategy import indicators as ind
from agent1.treasury import allocated_capital, apply_growth_rung_if_due, apply_unapplied_events, ensure_seed
from agent1.types import (
    Action,
    CandleKey,
    DayState,
    Decision,
    Fill,
    MarketSnapshot,
    OrderIntent,
    Position,
    RankedCandidate,
    RegimeName,
    ScanTick,
    Side,
    StepTrace,
    TickCommit,
)


NowFn = Callable[[], datetime]

# How often the derived CSV/archive views are rewritten when nothing traded.
EXPORT_EVERY_S = 900.0


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(s: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def snapshot_is_live(snapshot: MarketSnapshot) -> bool:
    """A real tape: at least one finite mark AND at least one closed bar.

    A lone ticker with empty bars is not a healthy beat. BTC mark + BTC bars
    also counts (regime tape). Empty/failed snapshot is not alive.
    """
    finite = [m for m in snapshot.marks.values() if math.isfinite(m.mid) and m.mid > 0]
    if not finite:
        return False

    def _closed(bars) -> bool:
        return any(getattr(b, "closed", False) for b in bars)

    if any(_closed(bars) for bars in snapshot.bars.values()):
        return True
    btc_mark = any(m.symbol.startswith("BTC/") for m in finite)
    btc_bars = (
        _closed(snapshot.btc_4h_bars)
        or any(_closed(bars) for sym, bars in snapshot.bars.items() if sym.startswith("BTC/"))
        or any(_closed(bars) for sym, bars in snapshot.bars_4h.items() if sym.startswith("BTC/"))
    )
    return btc_mark and btc_bars


class AgentLoop:
    def __init__(
        self,
        cfg: Config,
        feed,
        broker,
        store,
        recorder: DurableRecorder,
        notifier: Notifier,
        now_fn: NowFn | None = None,
    ) -> None:
        self.cfg = cfg
        self.feed = feed
        self.broker = broker
        self.store = store
        self.recorder = recorder
        self.notifier = notifier
        self.now_fn = now_fn or utc_now
        self._day: DayState | None = store.load_day()
        cash = store.load_cash()
        if cash is not None:
            self.broker.set_cash(cash)
        stored = store.load_positions()
        if stored:
            self.broker.replace_positions(stored)
        self._locks = list(store.load_locks())
        self._last_snapshot: MarketSnapshot | None = None
        self._last_btc_regime = RegimeName.RISK_OFF
        self._last_btc_reason = "no scan yet"
        self._halt_notified_day: str | None = None
        self._last_export: datetime | None = None
        ensure_seed(store, cfg, self.now_fn())
        apply_unapplied_events(store, broker, cfg)
        saved = store.meta("sizing_allocated")
        events = store.load_treasury_events()
        alloc = allocated_capital(events)
        if alloc <= 0:
            alloc = cfg.account.starting_equity
        self._sizing_allocated = float(saved) if saved else alloc
        self._allocated = alloc
        self._last_capital_reason = ""
        self._treasury_seen_id = events[-1].id if events else 0
        moved = store.meta("money_moved_at")
        self._money_moved_at = _parse_iso(moved) if moved else None

    def step(self) -> StepTrace:
        now = self.now_fn()
        self._refresh_allocation()
        snapshot = self._fetch_snapshot(now)
        return self._step_snapshot(snapshot, now, stamp=True)

    def run_once(self) -> StepTrace:
        return self.step()


    def step_or_sit_out(self) -> StepTrace | None:
        """One clock tick. Dead tape sits out: notify, no trade, no heartbeat.

        Unmarked seats do not abort the step — flatten counts them $0, buys are
        blocked, exits still run on marked names. PersistError and unexpected
        errors still raise — the book may be dirty.
        """
        try:
            return self.step()
        except VenueIOError:
            # _fetch_snapshot already notified. Do not stamp heartbeat.
            return None

    def run_forever(self) -> None:
        from agent1.power import rearm

        while True:
            rearm()
            self.step_or_sit_out()
            time.sleep(self.cfg.scan_seconds)

    def _refresh_allocation(self) -> None:
        apply_unapplied_events(self.store, self.broker, self.cfg)
        events = self.store.load_treasury_events()
        allocated = allocated_capital(events)
        if allocated <= 0:
            allocated = self.cfg.account.starting_equity
        self._allocated = allocated
        last_id = events[-1].id if events else 0
        if last_id != self._treasury_seen_id:
            # Money moved in or out (deposit, sweep, bank, rung). Equity rows from
            # before the move are not comparable, so the sit window restarts here.
            self._treasury_seen_id = last_id
            self._money_moved_at = self.now_fn()
            try:
                self.store.set_meta("money_moved_at", self._money_moved_at.isoformat())
            except PersistError:
                pass

    def _window_peak(self, flat, now: datetime) -> float:
        """High of the rolling sit window, today's equity included."""
        since = sit_window_start(self.cfg, now, self._money_moved_at)
        try:
            recorded = self.store.equity_peak_since(since)
        except PersistError:
            recorded = None
        peak = max(recorded or 0.0, flat.equity if flat.complete else 0.0)
        return peak if peak > 0 else self._allocated

    def _pulse_alive(self) -> None:
        stamp_heartbeat(self.cfg.heartbeat_path(), datetime.now(timezone.utc))

    def _fetch_snapshot(self, now: datetime) -> MarketSnapshot:
        try:
            wanted = self._candidate_symbols()
            snapshot = self.feed.fetch_snapshot(wanted, now, pulse=self._pulse_alive)
        except VenueIOError as exc:
            self.notifier.hard_error(str(exc))
            raise
        self._last_snapshot = snapshot
        missing = tuple(p.symbol for p in self.broker.positions() if p.symbol not in snapshot.marks)
        if missing:
            # Do not abort. Flatten-now omits these; can_enter blocks buys;
            # exits still run on seats that have a mark.
            self.notifier.hard_error(str(MarksIncomplete(missing)))
        return snapshot


    def _step_snapshot(self, snapshot: MarketSnapshot, now: datetime, stamp: bool) -> StepTrace:
        phases: list[str] = []
        exits: list[Fill] = []
        entries: list[Fill] = []
        decisions: list[Decision] = []
        candle_keys: list[CandleKey] = []

        phases.append("marks")
        # One read of the tape's regime for the whole tick. It is a property of
        # this frozen snapshot, so asking three times can only cost time.
        btc_reg = self._btc_regime(snapshot)
        self._last_btc_regime = btc_reg
        pre_cash = self.broker.cash()
        pre_positions = self.broker.positions()
        pre_locks = list(self._locks)
        self.broker.mark_excursions(snapshot.marks, snapshot.bars)

        phases.append("day_roll")
        flat = self.broker.flatten_now(snapshot.marks, snapshot.books)
        utc_date = now.astimezone(timezone.utc).date().isoformat()
        prev_date = None if self._day is None else self._day.utc_date
        if prev_date is not None and prev_date != utc_date:
            if apply_growth_rung_if_due(
                self.store, self.cfg, self.broker, flat, now, self.recorder
            ):
                self._refresh_allocation()
                flat = self.broker.flatten_now(snapshot.marks, snapshot.books)
        day = roll_day(self._day, now, flat.equity, self._sizing_allocated, flat.complete)
        if prev_date != day.utc_date:
            # New UTC day: seat budget may use the latest allocation. Mid-day deposits wait.
            self._sizing_allocated = self._allocated
        day = apply_daily_halt(day, flat.equity, self.cfg, flat.complete)
        self._maybe_notify_halt(day, flat)

        phases.append("capital")
        capital = assess_capital(
            flat,
            self._sizing_allocated,
            day.yesterday_lost,
            self.cfg,
        )
        if capital.reason != self._last_capital_reason:
            decisions.append(
                Decision(
                    as_of=now,
                    symbol="PORTFOLIO",
                    regime=btc_reg,
                    strategy="capital",
                    action=Action.HOLD if not day.halted else Action.SKIP,
                    reason=capital.reason,
                    details="",
                )
            )
            self._last_capital_reason = capital.reason


        phases.append("risk_exits")
        hard_exits, hard_decs = self._hard_exits(snapshot, now)
        exits.extend(hard_exits)
        decisions.extend(hard_decs)
        for pos in self.broker.positions():
            warn = max_hold_warning(pos, now, self.cfg)
            if warn:
                decisions.append(
                    Decision(
                        as_of=now,
                        symbol=pos.symbol,
                        regime=self._last_btc_regime,
                        strategy=pos.strategy,
                        action=Action.SKIP,
                        reason=warn,
                        details="max-hold is not a sell",
                    )
                )

        phases.append("halt_recheck")
        flat = self.broker.flatten_now(snapshot.marks, snapshot.books)
        day = apply_daily_halt(day, flat.equity, self.cfg, flat.complete)
        capital = assess_capital(flat, self._sizing_allocated, day.yesterday_lost, self.cfg)

        phases.append("universe")
        universe = self._scan_universe(snapshot)
        try:
            kraken_spots = self.feed.list_kraken_spots()
        except VenueIOError:
            kraken_spots = frozenset()
        phases.append("jail")
        try:
            jailed = observe_jail(self.cfg, snapshot, kraken_spots, now)
            jail_ok = True
        except JailUnreadable as exc:
            # Not knowing who cannot be sold is a reason to buy nothing, not a
            # reason to buy everything. Exits keep running; they always do.
            jailed = frozenset()
            jail_ok = False
            decisions.append(
                Decision(
                    as_of=now,
                    symbol="PORTFOLIO",
                    regime=btc_reg,
                    strategy="jail",
                    action=Action.SKIP,
                    reason=str(exc),
                    details="entries stopped while the jail cannot be read",
                )
            )

        phases.append("signal_sells")
        strat_exits, strat_decs = self._strategy_exits(snapshot, now)
        exits.extend(strat_exits)
        decisions.extend(strat_decs)

        phases.append("halt_recheck_after_sells")
        flat = self.broker.flatten_now(snapshot.marks, snapshot.books)
        day = apply_daily_halt(day, flat.equity, self.cfg, flat.complete)
        capital = assess_capital(flat, self._sizing_allocated, day.yesterday_lost, self.cfg)
        self._maybe_notify_halt(day, flat)

        phases.append("ranked_buys")
        buy_fills: list[Fill] = []
        if jail_ok:
            buy_fills, buy_decs, keys = self._ranked_buys(
                snapshot, universe, day, capital, flat, now, jailed, btc_reg
            )
            entries.extend(buy_fills)
            decisions.extend(buy_decs)
            candle_keys.extend(keys)
        if buy_fills:
            day = bump_trades(day, len(buy_fills))

        phases.append("persist")
        scan = ScanTick(
            as_of=now,
            n_marks=len(snapshot.marks),
            n_signals=sum(1 for d in buy_decs if d.action == Action.BUY),
            n_entries=len(entries),
            n_exits=len(exits),
            regime=btc_reg,
            halted=day.halted,
            preserve=capital.mode.value == "preserve",
            venues_alive=self.feed.venues_alive(),
            universe_n=len(universe),
        )
        commit = TickCommit(
            as_of=now,
            fills=tuple(exits + entries),
            positions=self.broker.positions(),
            decisions=tuple(decisions),
            candle_keys=tuple(candle_keys),
            scan=scan,
            day=day,
            cash=self.broker.cash(),
            pair_locks=tuple(self._locks),
            capital=capital,
            heartbeat_ts=now,
        )
        try:
            self.recorder.persist_then_journal(commit)
        except PersistError:
            live_fill = self.cfg.mode == "live" and bool(exits or entries)
            if live_fill:
                self.notifier.hard_error(
                    "live fill is in memory; SQLite write failed — not rewound (Kraken already moved)"
                )
            else:
                self.broker.set_cash(pre_cash)
                self.broker.replace_positions(pre_positions)
                self._locks = pre_locks
            raise
        if stamp and snapshot_is_live(snapshot):
            stamp_heartbeat(self.cfg.heartbeat_path(), now)
        self._day = day
        self._maybe_export(now, bool(exits or entries))
        return StepTrace(
            phases=tuple(phases),
            exits=tuple(exits),
            entries=tuple(entries),
            decisions=tuple(decisions),
            halted=day.halted,
            omitted_marks=flat.omitted_symbols,
            preserve=capital.mode.value == "preserve",
        )

    def _maybe_export(self, now: datetime, traded: bool) -> None:
        """CSV and the decision archive are derived views, not the book.

        Rewriting every table and the whole archive on every scan is a full
        database dump once a minute that only gets slower as the book grows. A
        fill refreshes them immediately; otherwise they run on a timer. SQLite
        stays the record either way, so a failed dump never stops the week.
        """
        due = (
            self._last_export is None
            or (now - self._last_export).total_seconds() >= EXPORT_EVERY_S
        )
        if not (traded or due):
            return
        self._last_export = now
        try:
            self.store.export_csv(self.cfg.csv_dir())
            self.store.write_decision_archive(self.cfg.decisions_archive_path())
        except OSError:
            pass

    def _maybe_notify_halt(self, day: DayState, flat) -> None:
        if day.halted and self._halt_notified_day != day.utc_date:
            self.notifier.halt(
                f"UTC day {day.utc_date}: flatten-now ${flat.equity:,.2f} "
                f"is down {self.cfg.risk.daily_halt_pct:.0%} from sod ${day.start_equity:,.2f}. "
                f"No new entries. Exits still run."
            )
            self._halt_notified_day = day.utc_date

    def _candidate_symbols(self) -> tuple[str, ...]:
        """Seated + BTC/ETH + top-volume. Empty top with no cache sits out."""
        seated = tuple(p.symbol for p in self.broker.positions())
        quotes = self.cfg.universe.quote_fallback
        cores = tuple(f"{base}/{q}" for base in ("BTC", "ETH") for q in quotes)
        top = self.feed.top_volume_symbols(self.cfg.universe.top_n_by_volume)
        if not top:
            raise VenueIOError(
                "universe",
                "top-volume empty and no last-good cache — dead tape, not a BTC-only scan",
            )
        return tuple(dict.fromkeys((*seated, *cores, *top)))

    def _btc_regime(self, snapshot: MarketSnapshot) -> RegimeName:
        """Signal math on closed bars. The crash gate may look at the live tape.

        Everywhere else in this book a forming candle is tape, not a close, and
        ADX/width obey that here too. The hard-day-drop gate is the one thing
        that gets today's unfinished bar, on purpose: it only ever refuses to
        buy, and a crash that started this morning should stop entries this
        morning, not tomorrow.

        Called once per tick. The regime is a property of the snapshot, so the
        tick reads it once and hands the answer to everything downstream.
        """
        btc_tape = self._bars(snapshot, "BTC", "1h")
        btc_closed = tuple(b for b in btc_tape if getattr(b, "closed", True))
        btc_4h = snapshot.btc_4h_bars or self._bars(snapshot, "BTC", "4h")
        if not btc_tape and not btc_4h:
            return RegimeName.RISK_OFF
        result = strategy_engine.evaluate(
            "BTC/USD",
            btc_closed,
            btc_4h,
            btc_4h,
            btc_tape,
            snapshot.funding,
            self.cfg,
            snapshot.as_of,
        )
        self._last_btc_reason = result.regime.reason
        return result.regime.name

    def _bars(self, snapshot: MarketSnapshot, base: str, tf: str) -> tuple:
        quotes = self.cfg.universe.quote_fallback
        src = snapshot.bars_4h if tf == "4h" else snapshot.bars
        for q in quotes:
            bars = src.get(f"{base}/{q}")
            if bars:
                return bars
        return ()

    def _closed_bars(self, snapshot: MarketSnapshot, symbol: str) -> tuple:
        bars = snapshot.bars.get(symbol, ())
        return tuple(b for b in bars if b.closed)

    def _exits(
        self, snapshot: MarketSnapshot, now: datetime, protection: bool
    ) -> tuple[list[Fill], list[Decision]]:
        """One walk of the seats. `protection` picks SMA200/ATR-trail vs Donchian.

        Which phase an exit belongs to is a property of the rule that fired, not
        of the words it used to describe itself.
        """
        fills: list[Fill] = []
        decs: list[Decision] = []
        for pos in list(self.broker.positions()):
            mark = snapshot.marks.get(pos.symbol)
            if mark is None:
                continue
            bars = self._closed_bars(snapshot, pos.symbol)
            book = snapshot.books.get(pos.symbol)
            verdict = check_exit(pos, mark, now, bars, self.cfg, book)
            if not verdict.should_exit:
                continue
            if verdict.is_protection is not protection:
                continue
            got = self._sell(pos, snapshot, now, verdict.reason, decs=decs)
            if got is not None:
                fills.append(got)
        return fills, decs

    def _hard_exits(self, snapshot: MarketSnapshot, now: datetime) -> tuple[list[Fill], list[Decision]]:
        return self._exits(snapshot, now, protection=True)

    def _strategy_exits(self, snapshot: MarketSnapshot, now: datetime) -> tuple[list[Fill], list[Decision]]:
        return self._exits(snapshot, now, protection=False)

    def _sell(
        self,
        pos: Position,
        snapshot: MarketSnapshot,
        now: datetime,
        reason: str,
        lock: bool = True,
        decs: list[Decision] | None = None,
    ) -> Fill | None:
        closed = self._closed_bars(snapshot, pos.symbol)
        signal_close = closed[-1].close_time if closed else None
        mark = snapshot.marks[pos.symbol]
        book = snapshot.books.get(pos.symbol)
        intent = OrderIntent(
            symbol=pos.symbol,
            side=Side.SELL,
            qty=pos.qty,
            reason=reason,
            strategy=pos.strategy,
        )
        # execute() prices, credits cash, and pops the seat together. Do not split.
        try:
            fill = self.broker.execute(intent, book, mark, now, None)
        except OrderUnfilled as exc:
            # A refused exit is the loudest thing that can happen to a seat: the
            # rule said get out and the venue said no, so the position is still
            # on and carrying whatever the rule was protecting against. This
            # used to return None and leave no record anywhere.
            if decs is not None:
                decs.append(
                    Decision(
                        as_of=now,
                        symbol=pos.symbol,
                        regime=self._last_btc_regime,
                        strategy=pos.strategy,
                        action=Action.SKIP,
                        reason=f"EXIT REFUSED — {exc}",
                        details=f"still seated; rule said: {reason}",
                    )
                )
            return None
        # Lock until the next candle after ANY exit so same-bar re-entry cannot print fake PnL.
        # A loss sits 12 candles; a green Donchian/SMA200 exit stays short.
        if lock:
            self._locks = [lk for lk in self._locks if lk.symbol != fill.symbol]
            stop_or_loss = fill.realized_pnl_usd < 0.0
            tag = "loss" if stop_or_loss else "exit"
            self._locks.append(
                lock_after_exit(
                    fill.symbol,
                    now,
                    self.cfg,
                    f"{tag} on {reason}",
                    signal_close=signal_close,
                    stop_or_loss=stop_or_loss,
                )
            )
        return fill

    def _scan_universe(self, snapshot: MarketSnapshot) -> tuple[str, ...]:
        """Watch the live tape. Fiat FX and leveraged junk stay out. Seated names stay.

        Kraken is the buy/sell door, not the only eye. Unlisted names still
        get marks, bars, and jail strikes. Age is not a gate.
        """
        try:
            kraken = self.feed.list_kraken_spots()
        except VenueIOError as exc:
            self.notifier.hard_error(str(exc))
            kraken = frozenset(sym for sym, bars in snapshot.bars.items() if bars)
        seated = tuple(p.symbol for p in self.broker.positions())
        with_bars = tuple(sym for sym, bars in snapshot.bars.items() if bars)
        filtered = filter_universe(
            with_bars,
            quotes=self.cfg.universe.quote_fallback,
            no_leveraged=self.cfg.universe.no_leveraged_tokens,
            kraken_listed=kraken,
            require_kraken=False,
        )
        return tuple(dict.fromkeys((*seated, *filtered)))

    def _ranked_buys(
        self,
        snapshot: MarketSnapshot,
        universe: tuple[str, ...],
        day: DayState,
        capital,
        flat,
        now: datetime,
        jailed: frozenset[str] = frozenset(),
        btc_reg: RegimeName = RegimeName.RISK_OFF,
    ) -> tuple[list[Fill], list[Decision], list[CandleKey]]:
        fills: list[Fill] = []
        decs: list[Decision] = []
        keys: list[CandleKey] = []
        ranked: list[RankedCandidate] = []
        window_peak = self._window_peak(flat, now)
        try:
            kraken = self.feed.list_kraken_spots()
        except VenueIOError:
            kraken = frozenset()

        btc_1h = self._bars(snapshot, "BTC", "1h")
        btc_4h = snapshot.btc_4h_bars or self._bars(snapshot, "BTC", "4h")
        for sym in universe:
            pair_bars = snapshot.bars.get(sym, ())
            closed = tuple(b for b in pair_bars if b.closed)
            if not closed:
                continue
            last = closed[-1]
            key = as_candle_key(last)
            if self.store.has_candle_key(key):
                continue
            bars_4h = snapshot.bars_4h.get(sym, ())
            result = strategy_engine.evaluate(
                sym,
                closed,
                bars_4h,
                btc_4h,
                btc_1h,
                snapshot.funding,
                self.cfg,
                now,
            )
            ranked.append(
                RankedCandidate(
                    strength=result.signal.strength,
                    signal=result.signal,
                    decision=result.decision,
                    candle_key=key,
                )
            )

        def _prio(row: RankedCandidate) -> tuple:
            b = row.signal.symbol.split("/")[0].split(":")[0]
            rank = 0 if b == "BTC" else 1 if b == "ETH" else 9
            return (rank, -row.strength)

        ranked.sort(key=_prio)
        # Counted in SQLite. Loading every fill the book has ever printed just to
        # count today's is a bill that grows forever for an answer that does not.
        entries_this = self.store.count_buys_since(
            bar_bucket_start(now, self.cfg.timeframe)
        )
        open_seats = self.cfg.account.seats - len(self.broker.positions())
        bar_cap = bar_entry_cap(self.cfg, capital.mode, day.yesterday_lost)
        for cand in ranked:
            signal = cand.signal
            decision = cand.decision
            decs.append(decision)
            if signal.side != Side.BUY:
                # This closed candle says no. It will still say no in sixty
                # seconds, so stop asking it.
                keys.append(cand.candle_key)
                continue
            listed = signal.symbol in kraken
            live_mark = snapshot.marks.get(signal.symbol)
            live_book = snapshot.books.get(signal.symbol)
            pair_bars = snapshot.bars.get(signal.symbol, ())
            closed_pair = tuple(b for b in pair_bars if b.closed)
            atr_pct = None
            if closed_pair:
                last_c = closed_pair[-1].close
                a = ind.atr(
                    ind.highs_of(closed_pair),
                    ind.lows_of(closed_pair),
                    ind.closes_of(closed_pair),
                    self.cfg.account.atr_period,
                )
                if a is not None and last_c > 0:
                    atr_pct = a / last_c
            verdict = can_enter(
                signal=signal,
                cfg=self.cfg,
                day=day,
                capital=capital,
                flat=flat,
                positions=self.broker.positions(),
                locks=self._locks,
                now=now,
                btc_regime=btc_reg,
                kraken_listed=listed,
                entries_this_bar=entries_this,
                open_seats=open_seats,
                allocated=self._allocated,
                window_peak=window_peak,
                mark=live_mark,
                book=live_book,
                pair_regime=decision.regime,
                atr_pct=atr_pct,
                jailed=signal.symbol in jailed,
            )
            if not verdict.allowed:
                decs.append(
                    Decision(
                        as_of=now,
                        symbol=signal.symbol,
                        regime=decision.regime,
                        strategy=signal.strategy,
                        action=Action.SKIP,
                        reason=verdict.reason,
                        details=capital.reason,
                    )
                )
                # "No room right now" is not "no". Seats free up mid-bar when a
                # stop fires, and burning the candle here meant the freed seat
                # sat empty until tomorrow. Every other refusal is settled for
                # this candle, so those keys are spent.
                if open_seats > 0 and entries_this < bar_cap:
                    keys.append(cand.candle_key)
                continue
            fill_mark = snapshot.marks.get(signal.symbol)
            fill_book = snapshot.books.get(signal.symbol)
            if fill_mark is None:
                decs.append(
                    Decision(
                        as_of=now,
                        symbol=signal.symbol,
                        regime=decision.regime,
                        strategy=signal.strategy,
                        action=Action.SKIP,
                        reason="no mark after risk allowed — skip",
                        details=capital.reason,
                    )
                )
                continue
            unit = buy_unit_cost(fill_book, fill_mark, self.cfg.slip_rate(), self.cfg.fee_rate())
            if unit <= 0:
                decs.append(
                    Decision(
                        as_of=now,
                        symbol=signal.symbol,
                        regime=decision.regime,
                        strategy=signal.strategy,
                        action=Action.SKIP,
                        reason="unusable worst-case fill",
                        details=capital.reason,
                    )
                )
                continue
            qty = floor_qty(verdict.size_usd / unit)
            if qty <= 0:
                decs.append(
                    Decision(
                        as_of=now,
                        symbol=signal.symbol,
                        regime=decision.regime,
                        strategy=signal.strategy,
                        action=Action.SKIP,
                        reason="qty floors to zero",
                        details=capital.reason,
                    )
                )
                continue
            intent = OrderIntent(
                symbol=signal.symbol,
                side=Side.BUY,
                qty=qty,
                reason=signal.reason,
                strategy=signal.strategy,
            )
            price = fill_price(Side.BUY, fill_book, fill_mark, self.cfg.slip_rate())
            fee = qty * price * self.cfg.fee_rate()
            pos = Position(
                symbol=signal.symbol,
                side=Side.BUY,
                qty=qty,
                entry_price=price,
                entry_time=now,
                high_water=price,
                strategy=signal.strategy,
                entry_fee=fee,
                low_water=price,
            )
            try:
                fill = self.broker.execute(intent, fill_book, fill_mark, now, pos)
            except OrderUnfilled as exc:
                decs.append(
                    Decision(
                        as_of=now,
                        symbol=signal.symbol,
                        regime=decision.regime,
                        strategy=signal.strategy,
                        action=Action.SKIP,
                        reason=str(exc),
                        details=capital.reason,
                    )
                )
                continue
            fills.append(fill)
            keys.append(cand.candle_key)
            entries_this += 1
            open_seats -= 1
            flat = self.broker.flatten_now(snapshot.marks, snapshot.books)
        return fills, decs, keys
