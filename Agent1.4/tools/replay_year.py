#!/usr/bin/env python3
"""Daily closed-bar paper replay of Agent 1.

Isolated instance (data/replay_year). Does not touch data/paper, port 8787,
or main.py. Paper fills only. Never withdraws or places a live order.

Walks official Kraken 1d closes. Fill is the same paper model: buy the ask /
sell the bid on a Kraken book from that day's last close +/- slip. No 1h
walk, no next-open helper, no invented tape.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent1.broker.paper import PaperBroker
from agent1.clock import AgentLoop
from agent1.config import load_config
from agent1.journal import Journal
from agent1.lock import ProcessLock
from agent1.market.candles import timeframe_delta
from agent1.market.feed import FakeFeed, _ccxt_bar
from agent1.notify import Notifier
from agent1.persist import DurableRecorder
from agent1.store.sqlite import Store
from agent1.treasury import ensure_seed
from agent1.types import Bar, Book, Mark, MarketSnapshot, Side

CHICAGO = ZoneInfo("America/Chicago")

UNIVERSE = (
    "BTC/USD",
    "ETH/USD",
    "XRP/USD",
    "XLM/USD",
    "HBAR/USD",
    "SOL/USD",
    "DOGE/USD",
    "LTC/USD",
    "LINK/USD",
    "ADA/USD",
    "AVAX/USD",
    "SUI/USD",
    "HYPE/USD",
    "CRV/USD",
    "AAVE/USD",
    "NEAR/USD",
    "UNI/USD",
    "TAO/USD",
)

# SMA200 needs 200 closed daily bars before the walk start. Official 1d last-720 covers it.
WARMUP_DAYS = 220
KRAKEN_PAGE = 720
PROGRESS_EVERY_DAYS = 7
# Adjacent daily closes farther than this are a HOLE. Refuse the walk.
HOLE_REFUSE_HOURS = 72.0
# First real Kraken spot print. Do not invent earlier bars.
LISTED_FROM = {
    "HYPE/USD": datetime(2026, 1, 27, 0, 0, tzinfo=timezone.utc),
}


class YearReplayLoop(AgentLoop):
    """Daily closed-bar walk. Fill at the sliced day's book — same paper model.

    Live paper uses real Kraken books. can_enter refuses venue != kraken
    and needs two unique mark venues (config min_venues=2). Replay stamps
    venue=kraken and venues (kraken, coinbase) from that day's last close.
    No next-open helper. No 1h walk.
    """

    def __init__(self, *args, walk_start=None, walk_end=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.walk_start = walk_start
        self.walk_end = walk_end
        self.halt_dates: set[str] = set()
        self.progress_rows: list[tuple[str, float, int]] = []

    def _slice_asof(self, live: MarketSnapshot, close_t: datetime) -> MarketSnapshot:
        """Closed daily bars through close_t. Books from that close +/- slip."""
        bars: dict[str, tuple[Bar, ...]] = {}
        for sym, seq in live.bars.items():
            kept = tuple(b for b in seq if b.closed and b.close_time <= close_t)
            if kept:
                bars[sym] = kept
        bars_4h: dict[str, tuple[Bar, ...]] = {}
        for sym, seq in live.bars_4h.items():
            kept = tuple(b for b in seq if b.closed and b.close_time <= close_t)
            if kept:
                bars_4h[sym] = kept
        btc_4h = tuple(b for b in live.btc_4h_bars if b.closed and b.close_time <= close_t)
        slip = self.cfg.slip_rate()
        marks: dict[str, Mark] = {}
        books: dict[str, Book] = {}
        for sym, seq in bars.items():
            px = seq[-1].close
            marks[sym] = Mark(sym, px, ("kraken", "coinbase"), close_t)
            books[sym] = Book(
                symbol=sym,
                venue="kraken",
                bid=px * (1.0 - slip),
                ask=px * (1.0 + slip),
                ts=close_t,
            )
        return MarketSnapshot(
            marks=marks,
            books=books,
            funding=(),
            btc_4h_bars=btc_4h,
            bars=bars,
            bars_4h=bars_4h,
            as_of=close_t,
        )

    def run_closed_bar_walk(self):
        now = self.now_fn()
        self._refresh_allocation()
        live = self._fetch_snapshot(now)
        closes = sorted(
            {b.close_time for seq in live.bars.values() for b in seq if b.closed}
        )
        if self.walk_start is not None:
            closes = [c for c in closes if c >= self.walk_start]
        if self.walk_end is not None:
            closes = [c for c in closes if c <= self.walk_end]
        if len(closes) < 2:
            raise RuntimeError("backtest needs at least two closed daily bars")
        for i in range(len(closes) - 1):
            gap_h = (closes[i + 1] - closes[i]).total_seconds() / 3600.0
            if gap_h > HOLE_REFUSE_HOURS:
                raise RuntimeError(
                    f"HOLE in 1d tape: {closes[i].isoformat()} -> {closes[i + 1].isoformat()} "
                    f"({gap_h:.1f}h). Refusing to walk adjacent daily rows across a gap. "
                    f"No invented P&L."
                )

        orig_export = self.store.export_csv
        self.store.export_csv = lambda dest=None: None

        traces = []
        last_i = len(closes) - 1
        t0 = time.monotonic()
        next_progress = closes[0]
        print(
            f"replay daily walk {closes[0].isoformat()} -> {closes[-1].isoformat()} "
            f"({len(closes)} signal bars)",
            flush=True,
        )
        try:
            for i, close_t in enumerate(closes):
                snap = self._slice_asof(live, close_t)
                traces.append(self._step_snapshot(snap, close_t, stamp=(i == last_i)))
                if self._day is not None and self._day.halted:
                    self.halt_dates.add(self._day.utc_date)
                if close_t >= next_progress or i == last_i:
                    flat = self.broker.flatten_now(snap.marks, snap.books)
                    fills_n = len(self.store.load_fills())
                    elapsed = time.monotonic() - t0
                    rate = (i + 1) / elapsed if elapsed > 0 else 0.0
                    remain = (last_i - i) / rate / 3600.0 if rate > 0 else float("nan")
                    chi = close_t.astimezone(CHICAGO).strftime("%Y-%m-%d %H:%M CT")
                    print(
                        f"  {chi}  bar {i + 1}/{last_i + 1}  "
                        f"flatten ${flat.equity:,.2f}  cash ${flat.cash:,.2f}  "
                        f"fills {fills_n}  halt_days {len(self.halt_dates)}  "
                        f"{rate:.1f} bars/s  eta {remain:.2f}h",
                        flush=True,
                    )
                    self.progress_rows.append(
                        (close_t.astimezone(timezone.utc).isoformat(), flat.equity, fills_n)
                    )
                    next_progress = close_t + timedelta(days=PROGRESS_EVERY_DAYS)
        finally:
            self.store.export_csv = orig_export
            self.store.export_csv(self.cfg.csv_dir())
        return tuple(traces)


def _safe_name(symbol: str, tf: str) -> str:
    return f"{symbol.replace('/', '_')}_{tf}.json"


def _load_rows(path: Path, symbol: str, tf: str) -> list[list[Any]]:
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return []
    if raw.get("symbol") != symbol or raw.get("timeframe") != tf:
        return []
    return list(raw.get("rows") or [])


def _save_rows(path: Path, symbol: str, tf: str, rows: list[list[Any]], extra: dict | None = None) -> None:
    body = {"symbol": symbol, "timeframe": tf, "rows": rows}
    if extra:
        body.update(extra)
    path.write_text(json.dumps(body, separators=(",", ":")), encoding="utf-8")


def _drop_prelisting(symbol: str, rows: list[list[Any]]) -> list[list[Any]]:
    listed = LISTED_FROM.get(symbol)
    if listed is None or not rows:
        return rows
    cut = int(listed.timestamp() * 1000)
    return [r for r in rows if int(r[0]) >= cut]


def fetch_ohlcv_recent(ex: Any, symbol: str, tf: str) -> list[list[Any]]:
    """Kraken public OHLC is capped at the last 720 candles. since cannot go older."""
    try:
        batch = ex.fetch_ohlcv(symbol, timeframe=tf, limit=KRAKEN_PAGE)
    except Exception as exc:
        print(f"  recent ohlcv {symbol} {tf} failed: {exc}", flush=True)
        return []
    out: list[list[Any]] = []
    for row in batch or []:
        try:
            ms = int(row[0])
        except (TypeError, ValueError, IndexError):
            continue
        out.append([ms, row[1], row[2], row[3], row[4], row[5]])
    return out


def _merge_rows(old: list[list[Any]], new: list[list[Any]]) -> list[list[Any]]:
    """Keep older cached bars; overlay newer official prints. No invented timestamps."""
    by: dict[int, list[Any]] = {}
    for row in old + new:
        try:
            ms = int(row[0])
        except (TypeError, ValueError, IndexError):
            continue
        by[ms] = [ms, row[1], row[2], row[3], row[4], row[5] if len(row) > 5 else 0]
    return [by[k] for k in sorted(by)]


def fetch_symbol_daily(ex: Any, symbol: str, cache_dir: Path) -> tuple[list[list[Any]], list[list[Any]]]:
    """Official Kraken 1d + 4h last-720, merged onto disk cache. No invented bars."""
    prev_1d = _drop_prelisting(symbol, _load_rows(cache_dir / _safe_name(symbol, "1d"), symbol, "1d"))
    prev_4h = _drop_prelisting(symbol, _load_rows(cache_dir / _safe_name(symbol, "4h"), symbol, "4h"))
    rows_1d = _drop_prelisting(symbol, _merge_rows(prev_1d, fetch_ohlcv_recent(ex, symbol, "1d")))
    rows_4h = _drop_prelisting(symbol, _merge_rows(prev_4h, fetch_ohlcv_recent(ex, symbol, "4h")))
    _save_rows(cache_dir / _safe_name(symbol, "1d"), symbol, "1d", rows_1d, extra={"source": "kraken_ohlcv"})
    _save_rows(cache_dir / _safe_name(symbol, "4h"), symbol, "4h", rows_4h, extra={"source": "kraken_ohlcv"})
    print(f"  ready {symbol}: {len(rows_1d)} 1d, {len(rows_4h)} 4h", flush=True)
    return rows_1d, rows_4h


def rows_to_bars(symbol: str, tf: str, rows: list[list[Any]], now: datetime) -> tuple[Bar, ...]:
    step = timeframe_delta(tf)
    closed_open = now.astimezone(timezone.utc) - step
    out: list[Bar] = []
    for row in rows:
        try:
            ms = int(row[0])
        except (TypeError, ValueError, IndexError):
            continue
        open_time = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
        closed = open_time <= closed_open
        bar = _ccxt_bar(symbol, tf, row, closed)
        if bar is not None:
            out.append(bar)
    return tuple(b for b in out if b.closed)


def build_snapshot(
    bars: dict[str, tuple[Bar, ...]],
    bars_4h: dict[str, tuple[Bar, ...]],
    now: datetime,
) -> MarketSnapshot:
    marks: dict[str, Mark] = {}
    books: dict[str, Book] = {}
    for sym, seq in bars.items():
        if not seq:
            continue
        px = seq[-1].close
        marks[sym] = Mark(sym, px, ("kraken", "coinbase"), now)
        books[sym] = Book(sym, "kraken", bid=px * 0.9995, ask=px * 1.0005, ts=now)
    btc_4h = bars_4h.get("BTC/USD") or bars_4h.get("BTC/USDT") or ()
    return MarketSnapshot(
        marks=marks,
        books=books,
        funding=(),
        btc_4h_bars=btc_4h,
        bars=bars,
        bars_4h=bars_4h,
        as_of=now,
    )


def wipe_instance_state(data_dir: Path) -> None:
    """Drop prior walk artifacts. Keep ohlcv/ cache."""
    keep = {"ohlcv"}
    if not data_dir.exists():
        return
    for p in data_dir.iterdir():
        if p.name in keep:
            continue
        if p.is_file():
            p.unlink()
        elif p.is_dir() and p.name in {"csv"}:
            for child in p.rglob("*"):
                if child.is_file():
                    child.unlink()


def max_drawdown(equities: list[float]) -> float:
    if not equities:
        return 0.0
    peak = equities[0]
    worst = 0.0
    for x in equities:
        if x > peak:
            peak = x
        dd = (peak - x) / peak if peak > 0 else 0.0
        if dd > worst:
            worst = dd
    return worst


def write_equity_csv(store_path: Path, dest: Path) -> int:
    conn = sqlite3.connect(str(store_path))
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT ts, equity, cash FROM equity_ticks ORDER BY ts").fetchall()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("w", encoding="utf-8", newline="") as fh:
        fh.write("ts_utc,ts_ct,equity,cash\n")
        for r in rows:
            ts = datetime.fromisoformat(str(r["ts"]))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            fh.write(
                f"{ts.astimezone(timezone.utc).isoformat()},"
                f"{ts.astimezone(CHICAGO).isoformat()},"
                f"{float(r['equity']):.6f},{float(r['cash']):.6f}\n"
            )
    conn.close()
    return len(rows)


def _parse_dt(s: str) -> datetime:
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def collect_report(
    cfg,
    store: Store,
    loop: YearReplayLoop,
    listed: tuple[str, ...],
    missing: tuple[str, ...],
    walk_start: datetime,
    walk_end: datetime,
    smoke: bool,
) -> str:
    fills = store.load_fills()
    buys = [f for f in fills if f.side is Side.BUY]
    sells = [f for f in fills if f.side is Side.SELL]
    wins = [f for f in sells if f.realized_pnl_usd > 0]
    losses = [f for f in sells if f.realized_pnl_usd < 0]
    flats = [f for f in sells if f.realized_pnl_usd == 0]
    fee_total = sum((f.fee_usd or f.fee) for f in fills)

    conn = sqlite3.connect(str(cfg.db_path()))
    conn.row_factory = sqlite3.Row
    eq_rows = conn.execute("SELECT ts, equity, cash FROM equity_ticks ORDER BY ts").fetchall()
    equities = [float(r["equity"]) for r in eq_rows]
    start_eq = cfg.account.starting_equity
    if eq_rows:
        end_eq = float(eq_rows[-1]["equity"])
        end_cash = float(eq_rows[-1]["cash"])
        end_ts = _parse_dt(str(eq_rows[-1]["ts"]))
    else:
        end_eq = start_eq
        end_cash = start_eq
        end_ts = walk_end

    open_pos = store.load_positions()
    dd = max_drawdown(equities)
    dd_usd = 0.0
    if equities:
        peak = equities[0]
        worst_usd = 0.0
        for x in equities:
            if x > peak:
                peak = x
            if peak - x > worst_usd:
                worst_usd = peak - x
        dd_usd = worst_usd

    seated_names = sorted({f.symbol for f in buys})
    never = [s for s in listed if s not in seated_names]

    skip_reasons: dict[str, dict[str, int]] = {s: {} for s in never}
    if never:
        qmarks = ",".join("?" * len(never))
        decs = conn.execute(
            f"SELECT symbol, reason FROM decisions WHERE symbol IN ({qmarks}) AND action='skip'",
            never,
        ).fetchall()
        for r in decs:
            reason = str(r["reason"])
            key = reason
            for needle in (
                "SMA200",
                "sma_trend",
                "RISK_OFF",
                "not above SMA",
                "ADX",
                "Donchian",
                "no free seats",
                "pair locked",
                "daily halt",
                "already seated",
                "not enough bars",
            ):
                if needle.lower() in reason.lower():
                    key = needle
                    break
            skip_reasons[str(r["symbol"])][key] = skip_reasons[str(r["symbol"])].get(key, 0) + 1
    conn.close()

    def _fill_lines(symbol: str) -> list[str]:
        rows = [f for f in fills if f.symbol == symbol]
        if not rows:
            return [f"  {symbol}: no fills"]
        lines = [
            f"  {symbol}: {sum(1 for f in rows if f.side is Side.BUY)} buys, "
            f"{sum(1 for f in rows if f.side is Side.SELL)} sells"
        ]
        for f in rows:
            chi = f.ts.astimezone(CHICAGO).strftime("%Y-%m-%d %H:%M CT")
            extra = ""
            if f.side is Side.SELL:
                extra = f"  pnl ${f.realized_pnl_usd:,.2f}"
            lines.append(
                f"    {chi}  {f.side.value.upper()} qty {f.qty:.8g} @ {f.price:.8g} "
                f"fee ${f.fee_usd or f.fee:.4f}{extra}  - {f.reason}"
            )
        return lines

    biggest_win = max(sells, key=lambda f: f.realized_pnl_usd) if sells else None
    biggest_loss = min(sells, key=lambda f: f.realized_pnl_usd) if sells else None

    kind = "2-day smoke" if smoke else "one-year closed-daily paper replay"
    lines = [
        f"Agent 1 {kind} - paper only",
        f"Instance: {cfg.instance.name}",
        f"Data dir: {cfg.data_dir}",
        f"Walk (signal closes): {walk_start.astimezone(CHICAGO).strftime('%Y-%m-%d %H:%M CT')} "
        f"-> {walk_end.astimezone(CHICAGO).strftime('%Y-%m-%d %H:%M CT')}",
        f"Universe listed on Kraken: {', '.join(listed) if listed else '(none)'}",
        f"Skipped (not on Kraken or no bars): {', '.join(missing) if missing else '(none)'}",
        "",
        "RULES (unchanged from config.paper.yaml): "
        f"${start_eq:,.0f} start, {cfg.account.seats} seats, "
        f"${cfg.account.seat_cap_usd:.0f} cap, "
        f"Donchian 20/10 + SMA200, {cfg.risk.daily_halt_pct:.0%} halt, "
        f"{cfg.risk.max_new_entries_per_bar} entries/bar, "
        f"{cfg.risk.pair_lock_after_stop_candles}d stop lock, SMA{cfg.strategy.sma_trend}.",
        "Fill model: same as paper — buy ask / sell bid on the Kraken book from that day's "
        "last close +/- slip. No next-open helper. Closed daily bars only.",
        "",
        "NUMBERS (from this replay's sqlite - not invented)",
        f"  Starting equity: ${start_eq:,.2f}",
        f"  Ending flatten-now: ${end_eq:,.2f}  (cash ${end_cash:,.2f}) at {end_ts.astimezone(CHICAGO).strftime('%Y-%m-%d %H:%M CT')}",
        f"  Change: ${end_eq - start_eq:,.2f} ({(end_eq / start_eq - 1.0) * 100.0:+.2f}%)",
        f"  Max drawdown: {dd:.2%} (${dd_usd:,.2f} off peak flatten)",
        f"  Halt days (UTC dates with daily halt on): {len(loop.halt_dates)}"
        + (f" - {', '.join(sorted(loop.halt_dates))}" if loop.halt_dates else ""),
        f"  Trade tickets: {len(fills)}  (buys {len(buys)}, sells {len(sells)})",
        f"  Closed sells: {len(wins)} wins / {len(losses)} losses / {len(flats)} flat",
        f"  Realized P&L on sells: ${sum(f.realized_pnl_usd for f in sells):,.2f}",
        f"  Total fees: ${fee_total:,.2f}",
        f"  Open seats at end: {len(open_pos)}"
        + (
            " - "
            + ", ".join(
                f"{p.symbol} qty {p.qty:.8g} @ {p.entry_price:.8g}"
                for p in open_pos
            )
            if open_pos
            else ""
        ),
        "",
    ]

    if biggest_win is not None:
        lines.append(
            f"  Biggest win: {biggest_win.symbol} ${biggest_win.realized_pnl_usd:,.2f} "
            f"sold {biggest_win.ts.astimezone(CHICAGO).strftime('%Y-%m-%d %H:%M CT')} "
            f"@ {biggest_win.price:.8g} - {biggest_win.reason}"
        )
    else:
        lines.append("  Biggest win: none (no sells)")
    if biggest_loss is not None:
        lines.append(
            f"  Biggest loss: {biggest_loss.symbol} ${biggest_loss.realized_pnl_usd:,.2f} "
            f"sold {biggest_loss.ts.astimezone(CHICAGO).strftime('%Y-%m-%d %H:%M CT')} "
            f"@ {biggest_loss.price:.8g} - {biggest_loss.reason}"
        )
    else:
        lines.append("  Biggest loss: none (no sells)")

    lines.append("")
    lines.append("XRP")
    lines.extend(_fill_lines("XRP/USD"))
    lines.append("")
    lines.append("HBAR")
    lines.extend(_fill_lines("HBAR/USD"))
    lines.append("")
    lines.append("XLM")
    lines.extend(_fill_lines("XLM/USD"))
    lines.append("")
    lines.append("Names that never got a seat")
    if not never:
        lines.append("  Every listed name had at least one buy fill.")
    else:
        for sym in never:
            reasons = skip_reasons.get(sym) or {}
            if not reasons:
                lines.append(f"  {sym}: no skip-decision rows (never evaluated, or missing bars)")
                continue
            top = sorted(reasons.items(), key=lambda kv: kv[1], reverse=True)[:5]
            detail = ", ".join(f"{k} x{v}" for k, v in top)
            lines.append(f"  {sym}: {detail}")

    lines.append("")
    lines.append("This is paper. No live orders. Live paper week (data/paper, port 8787) was not written.")
    return "\n".join(lines) + "\n"


def audit_cache(cache_dir: Path, walk_start: datetime, walk_end: datetime) -> list[dict]:
    warmup = walk_start - timedelta(days=WARMUP_DAYS)
    rows_out = []
    for tf in ("1d", "4h"):
        for sym in UNIVERSE:
            raw_rows = _drop_prelisting(sym, _load_rows(cache_dir / _safe_name(sym, tf), sym, tf))
            ts = []
            for r in raw_rows:
                try:
                    ts.append(int(r[0]))
                except Exception:
                    continue
            ts.sort()
            rec = {
                "symbol": sym, "tf": tf, "n": len(ts), "first_utc": "", "last_utc": "",
                "span_d": 0.0, "max_gap_h": 0.0, "max_gap_in_walk_h": 0.0,
                "gap_note": "", "honest": False, "first_real": "",
            }
            if not ts:
                rec["gap_note"] = "EMPTY"
                rows_out.append(rec)
                continue
            first = datetime.fromtimestamp(ts[0] / 1000, tz=timezone.utc)
            last = datetime.fromtimestamp(ts[-1] / 1000, tz=timezone.utc)
            rec["first_utc"] = first.strftime("%Y-%m-%d %H:%M")
            rec["last_utc"] = last.strftime("%Y-%m-%d %H:%M")
            rec["first_real"] = rec["first_utc"]
            rec["span_d"] = (ts[-1] - ts[0]) / 86400000
            max_gap = 0.0
            max_walk = 0.0
            worst = None
            walk_ms0 = int(walk_start.timestamp() * 1000)
            walk_ms1 = int(walk_end.timestamp() * 1000)
            for a, b in zip(ts, ts[1:]):
                g = (b - a) / 3600000
                if g > max_gap:
                    max_gap = g
                    worst = (a, b, g)
                if b >= walk_ms0 and a <= walk_ms1 and g > max_walk:
                    max_walk = g
            rec["max_gap_h"] = max_gap
            rec["max_gap_in_walk_h"] = max_walk
            if worst and worst[2] > HOLE_REFUSE_HOURS:
                fa = datetime.fromtimestamp(worst[0] / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
                fb = datetime.fromtimestamp(worst[1] / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
                rec["gap_note"] = f"max {worst[2]:.1f}h {fa}->{fb} UTC"
            listed = LISTED_FROM.get(sym)
            covers_start = first <= warmup + timedelta(days=2)
            if listed is not None:
                covers_start = first <= listed + timedelta(days=2)
            covers_end = last >= walk_end - timedelta(days=2)
            if tf == "1d":
                rec["honest"] = rec["n"] >= 200 and covers_end and max_walk <= HOLE_REFUSE_HOURS and covers_start
            else:
                rec["honest"] = rec["n"] >= 50 and covers_end and max_walk <= 24
            rows_out.append(rec)
    return rows_out


def format_coverage(rows: list[dict], title: str) -> str:
    lines = [
        title,
        f"Written {datetime.now(CHICAGO).strftime('%Y-%m-%d %H:%M CT')}",
        "Wanted window: 2025-08-19 -> 2026-08-19 plus 220d SMA200 warmup. Official Kraken 1d/4h last-720. No invented bars.",
        "HYPE: not on Kraken before 2026-01-27. A multi-day jump is a HOLE, not one bar.",
        "Walk refuses adjacent daily closes > 72h.",
        "",
        f"{'symbol':10} {'tf':3} {'n':>6} {'first_utc':16} {'last_utc':16} {'span_d':>7} {'max_gap_h':>9} {'walk_gap_h':>10} honest  notes",
    ]
    for r in rows:
        lines.append(
            f"{r['symbol']:10} {r['tf']:3} {r['n']:6} {r['first_utc']:16} {r['last_utc']:16} "
            f"{r['span_d']:7.1f} {r['max_gap_h']:9.1f} {r['max_gap_in_walk_h']:10.1f} "
            f"{'YES' if r['honest'] else 'NO':6} {r['gap_note']}"
        )
    d1 = [r for r in rows if r["tf"] == "1d"]
    lines.append("")
    lines.append(f"1d honest names: {sum(1 for r in d1 if r['honest'])}/{len(d1)}")
    return chr(10).join(lines) + chr(10)


def year_is_walkable(rows: list[dict]) -> tuple[bool, str]:
    btc = next((r for r in rows if r["tf"] == "1d" and r["symbol"] == "BTC/USD"), None)
    eth = next((r for r in rows if r["tf"] == "1d" and r["symbol"] == "ETH/USD"), None)
    if btc is None or not btc["honest"]:
        return False, "BTC/USD 1d is not an honest year (hole or stub). Walk refused."
    if eth is None or not eth["honest"]:
        return False, "ETH/USD 1d is not an honest year (hole or stub). Walk refused."
    if btc["max_gap_in_walk_h"] > HOLE_REFUSE_HOURS:
        return False, f"BTC 1d walk gap {btc['max_gap_in_walk_h']:.1f}h is a HOLE. Walk refused."
    if btc["n"] < 300:
        return False, f"BTC 1d only {btc['n']} bars — not a year plus SMA200 warmup. Walk refused."
    return True, "BTC/ETH 1d continuous enough to walk"


def run_walk(
    cfg,
    snapshot: MarketSnapshot,
    listed: tuple[str, ...],
    walk_start: datetime,
    walk_end: datetime | None,
) -> YearReplayLoop:
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    notifier = Notifier(cfg.alerts_path())
    lock = ProcessLock(cfg.lock_path())
    lock.acquire()
    store = Store(cfg.db_path())
    ensure_seed(store, cfg, walk_start)
    journal = Journal(cfg.journal_path())
    recorder = DurableRecorder(store, journal, lock)
    cash = store.load_cash()
    broker = PaperBroker(cfg, cash=cash)
    feed = FakeFeed(
        snapshot,
        kraken_spots=frozenset(listed),
        top=listed,
        alive=("kraken",),
    )
    loop = YearReplayLoop(
        cfg,
        feed,
        broker,
        store,
        recorder,
        notifier,
        walk_start=walk_start,
        walk_end=walk_end,
    )
    try:
        loop.run_closed_bar_walk()
    finally:
        recorder.persist_then_release_lock()
    return loop


def load_replay_config(data_dir: Path, instance: str):
    os.environ["AGENT1_DATA_DIR"] = str(data_dir.resolve())
    os.environ["AGENT1_INSTANCE"] = instance
    os.environ["MODE"] = "paper"
    os.environ.pop("ALLOW_LIVE", None)
    cfg_path = ROOT / "config.paper.yaml"
    cfg = load_config(cfg_path)
    if cfg.data_dir.resolve() != data_dir.resolve():
        raise RuntimeError(f"data_dir mismatch: {cfg.data_dir} != {data_dir}")
    if cfg.instance.name != instance:
        raise RuntimeError(f"instance mismatch: {cfg.instance.name} != {instance}")
    paper_dir = (ROOT / "data" / "paper").resolve()
    if cfg.data_dir.resolve() == paper_dir:
        raise RuntimeError("refusing to write the live paper week data_dir")
    return cfg


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    p = argparse.ArgumentParser(description="Agent 1 daily closed-bar paper replay. Isolated. No 8787.")
    p.add_argument("--smoke-days", type=int, default=0, help="if >0, walk only this many days then exit")
    p.add_argument("--skip-fetch", action="store_true", help="use ohlcv cache only")
    p.add_argument("--keep-state", action="store_true", help="do not wipe sqlite/journal before the walk")
    args = p.parse_args(argv)

    data_dir = (ROOT / "data" / "replay_year").resolve()
    paper_dir = (ROOT / "data" / "paper").resolve()
    if data_dir == paper_dir:
        print("refusing: replay dir equals live paper dir", file=sys.stderr)
        return 2

    now = datetime.now(timezone.utc)
    walk_start = datetime(2025, 8, 19, 0, 0, tzinfo=CHICAGO).astimezone(timezone.utc)
    fetch_start = walk_start - timedelta(days=WARMUP_DAYS)

    print(f"replay_year  data={data_dir}  now={now.astimezone(CHICAGO).isoformat()}", flush=True)
    print(f"walk_start {walk_start.isoformat()}  fetch_start {fetch_start.isoformat()}", flush=True)
    print("will not touch data/paper or bind 8787", flush=True)
    print("daily lock: official Kraken 1d last-720 + 4h for BTC SMA50. No 1h next-open.", flush=True)

    import ccxt

    ex = ccxt.kraken({"enableRateLimit": True, "timeout": 30000})
    cache_dir = data_dir / "ohlcv"
    cache_dir.mkdir(parents=True, exist_ok=True)

    markets = {}
    if not args.skip_fetch:
        try:
            markets = ex.load_markets()
        except Exception as exc:
            print(f"kraken load_markets failed: {exc}", file=sys.stderr)
            return 1

    missing: list[str] = []
    listed: list[str] = []
    bars: dict[str, tuple[Bar, ...]] = {}
    bars_4h: dict[str, tuple[Bar, ...]] = {}

    for sym in UNIVERSE:
        on_kraken = True
        if markets:
            m = markets.get(sym)
            if m is None or not m.get("spot", False) or m.get("active") is False:
                on_kraken = False
        if not on_kraken and not (cache_dir / _safe_name(sym, "1d")).exists():
            print(f"SKIP {sym}: not an active Kraken spot (no invented prices)", flush=True)
            missing.append(sym)
            continue
        print(f"fetch {sym} ...", flush=True)
        try:
            if args.skip_fetch:
                d1_rows = _drop_prelisting(sym, _load_rows(cache_dir / _safe_name(sym, "1d"), sym, "1d"))
                h4_rows = _drop_prelisting(sym, _load_rows(cache_dir / _safe_name(sym, "4h"), sym, "4h"))
            else:
                d1_rows, h4_rows = fetch_symbol_daily(ex, sym, cache_dir)
        except Exception as exc:
            print(f"SKIP {sym}: fetch failed ({exc})", flush=True)
            missing.append(sym)
            continue
        d1 = rows_to_bars(sym, "1d", d1_rows, now)
        h4 = rows_to_bars(sym, "4h", h4_rows, now)
        if len(d1) < 2:
            print(f"SKIP {sym}: fewer than 2 closed 1d bars ({len(d1)})", flush=True)
            missing.append(sym)
            continue
        listed.append(sym)
        bars[sym] = d1
        bars_4h[sym] = h4

    if "BTC/USD" not in bars:
        print("BLOCKER: BTC/USD 1d bars missing - cannot classify regime", file=sys.stderr)
        return 1

    snapshot = build_snapshot(bars, bars_4h, now)
    print(
        f"snapshot symbols={len(snapshot.bars)} "
        f"btc_4h={len(snapshot.btc_4h_bars)} "
        f"missing={missing}",
        flush=True,
    )

    listed_t = tuple(listed)
    missing_t = tuple(missing)

    if args.smoke_days and args.smoke_days > 0:
        smoke_dir = data_dir / "_smoke2d"
        if not args.keep_state:
            wipe_instance_state(smoke_dir)
        cfg = load_replay_config(smoke_dir, "replay_year_smoke")
        walk_end = walk_start + timedelta(days=args.smoke_days)
        print(f"SMOKE {args.smoke_days}d -> {cfg.data_dir}", flush=True)
        loop = run_walk(cfg, snapshot, listed_t, walk_start, walk_end)
        report = collect_report(cfg, loop.store, loop, listed_t, missing_t, walk_start, walk_end, smoke=True)
        report_path = smoke_dir / "SMOKE.txt"
        report_path.write_text(report, encoding="utf-8")
        write_equity_csv(cfg.db_path(), smoke_dir / "equity.csv")
        print(report)
        print(f"wrote {report_path}", flush=True)
        return 0

    walk_end_wanted = datetime(2026, 8, 19, 23, 59, tzinfo=CHICAGO).astimezone(timezone.utc)
    cov_rows = audit_cache(cache_dir, walk_start, walk_end_wanted)
    cov_txt = format_coverage(cov_rows, "TAPE COVERAGE (from official 1d/4h JSON cache, not invented)")
    report_path = data_dir / "REPORT.txt"
    report_path.write_text(
        "Agent 1 year-replay coverage — paper only\n"
        "Isolated data/replay_year. Did not write data/paper. Did not bind 8787.\n\n"
        + cov_txt,
        encoding="utf-8",
    )
    print(cov_txt, flush=True)
    print(f"wrote coverage to {report_path} BEFORE any year walk", flush=True)
    ok, why = year_is_walkable(cov_rows)
    if not ok:
        msg = (
            "BLOCKER: " + why + "\n"
            "Not walking a stub or a holed tape. No invented P&L.\n"
        )
        report_path.write_text(report_path.read_text(encoding="utf-8") + "\n" + msg, encoding="utf-8")
        print(msg, flush=True)
        return 3

    if not args.keep_state:
        wipe_instance_state(data_dir)
    cfg = load_replay_config(data_dir, "replay_year")
    print(f"YEAR walk -> {cfg.data_dir}", flush=True)
    loop = run_walk(cfg, snapshot, listed_t, walk_start, None)
    closes = sorted(
        {b.close_time for seq in snapshot.bars.values() for b in seq if b.closed and b.close_time >= walk_start}
    )
    walk_end = closes[-1] if closes else now
    report = collect_report(cfg, loop.store, loop, listed_t, missing_t, walk_start, walk_end, smoke=False)
    report_path = data_dir / "REPORT.txt"
    report_path.write_text(
        "Agent 1 one-year closed-daily paper replay\n"
        "Paper only. Isolated data/replay_year. Did not write data/paper. Did not bind 8787.\n\n"
        + cov_txt + "\n========== WALK NUMBERS (from this replay sqlite / journal) ==========\n"
        + report,
        encoding="utf-8",
    )
    n = write_equity_csv(cfg.db_path(), data_dir / "equity.csv")
    print(report)
    print(f"wrote {report_path} and equity.csv ({n} rows)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
