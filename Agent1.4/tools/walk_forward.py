#!/usr/bin/env python3
"""Walk-forward of the FROZEN Donchian+regime brain.

Isolated instance (data/walk_forward). Does not touch data/paper or 8787.
Paper fills only. Same fees/slip as config.paper.yaml. No parameter search.

Kraken public OHLC is last-720. 4h SMA50 (the live BTC gate) is only defined
on the last ~120 days of 4h tape. Walking an earlier year would print RISK_OFF
from missing tape and pretend the strategy sat out. This tool refuses that.
It walks the honest intersection, then scores three contiguous OOS folds on
the compounded book. Parameters never move.
"""

from __future__ import annotations

from dataclasses import replace
import argparse
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
_TOOLS = Path(__file__).resolve().parent
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

from agent1.types import Side
from replay_year import (
    CHICAGO,
    UNIVERSE,
    _drop_prelisting,
    _load_rows,
    _safe_name,
    build_snapshot,
    collect_report,
    fetch_symbol_daily,
    load_replay_config,
    max_drawdown,
    rows_to_bars,
    run_walk,
    wipe_instance_state,
    write_equity_csv,
)

SMA4H = 50
SMA1D = 200
FOLDS = 3


def honest_window(bars, bars_4h) -> tuple[datetime, datetime]:
    btc_d = bars.get("BTC/USD") or ()
    btc_4 = bars_4h.get("BTC/USD") or ()
    if len(btc_4) < SMA4H:
        raise RuntimeError(
            f"BTC 4h only {len(btc_4)} bars — SMA50 not defined. Refusing a fake year."
        )
    if len(btc_d) < SMA1D:
        raise RuntimeError(
            f"BTC 1d only {len(btc_d)} bars — SMA200 not defined. Refusing."
        )
    start = max(btc_4[SMA4H - 1].close_time, btc_d[SMA1D - 1].close_time)
    last_4 = btc_4[-1].close_time
    last_d = btc_d[-1].close_time
    end = min(last_4, last_d)
    if end <= start:
        raise RuntimeError(
            f"honest window empty: start {start.isoformat()} end {end.isoformat()}"
        )
    return start, end


def btc_closes(bars) -> list[tuple[datetime, float]]:
    seq = bars.get("BTC/USD") or ()
    return [(b.close_time, b.close) for b in seq if b.closed]


def bh_equity(path: list[tuple[datetime, float]], start_eq: float, fee: float, slip: float) -> list[float]:
    """Buy BTC on the first close, hold. Mark each day at bid*(1-fee)."""
    if not path:
        return []
    px0 = path[0][1]
    buy_px = px0 * (1.0 + slip)
    qty = start_eq / (buy_px * (1.0 + fee)) if buy_px > 0 else 0.0
    out = []
    for _, px in path:
        sell_px = px * (1.0 - slip)
        out.append(qty * sell_px * (1.0 - fee))
    return out


def load_equity_rows(db_path: Path) -> list[tuple[datetime, float, float]]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT ts, equity, cash FROM equity_ticks ORDER BY ts").fetchall()
    conn.close()
    out = []
    for r in rows:
        ts = datetime.fromisoformat(str(r["ts"]))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        out.append((ts.astimezone(timezone.utc), float(r["equity"]), float(r["cash"])))
    return out


def fold_bounds(closes: list[datetime], n: int) -> list[tuple[datetime, datetime, str]]:
    if len(closes) < n * 10:
        raise RuntimeError(
            f"only {len(closes)} signal days — not enough for {n} folds of 10+ days"
        )
    size = len(closes) // n
    bounds = []
    for i in range(n):
        a = closes[i * size]
        b = closes[-1] if i == n - 1 else closes[(i + 1) * size] - timedelta(microseconds=1)
        label = f"F{i + 1} {a.astimezone(CHICAGO).strftime('%Y-%m-%d')} -> {b.astimezone(CHICAGO).strftime('%Y-%m-%d')}"
        bounds.append((a, b, label))
    return bounds


def score_folds(
    *,
    cfg,
    store,
    loop,
    bars,
    walk_start: datetime,
    walk_end: datetime,
) -> str:
    eq = load_equity_rows(cfg.db_path())
    fills = store.load_fills()
    start_eq = cfg.account.starting_equity
    fee = cfg.fee_rate()
    slip = cfg.slip_rate()
    btc_path = [(t, px) for t, px in btc_closes(bars) if walk_start <= t <= walk_end]
    closes = [t for t, _ in btc_path]
    bounds = fold_bounds(closes, FOLDS)

    def slice_eq(a, b):
        rows = [r for r in eq if a <= r[0] <= b]
        return rows

    def slice_fills(a, b):
        return [f for f in fills if a <= f.ts <= b]

    lines = [
        "WALK-FORWARD — frozen Donchian 20/10 + SMA200 + BTC 4h SMA50 RISK_OFF",
        "No parameter search. Same paper fill: ask/bid, 80 bps taker, 5 bps slip.",
        f"Honest window (4h SMA50 defined): {walk_start.astimezone(CHICAGO).strftime('%Y-%m-%d %H:%M CT')} "
        f"-> {walk_end.astimezone(CHICAGO).strftime('%Y-%m-%d %H:%M CT')}",
        f"Signal days: {len(closes)}. Folds: {FOLDS} contiguous OOS slices of the compounded book.",
        "A seat opened in F1 can close in F2 — that is how the live book runs.",
        "BTC B&H: $5,000 into BTC on fold-start close, marked daily bid*(1-fee).",
        "",
    ]

    # Whole window
    if eq:
        end_eq = eq[-1][1]
        dd = max_drawdown([r[1] for r in eq])
    else:
        end_eq = start_eq
        dd = 0.0
    bh_all = bh_equity(btc_path, start_eq, fee, slip)
    bh_end = bh_all[-1] if bh_all else start_eq
    bh_dd = max_drawdown(bh_all)
    sells = [f for f in fills if f.side is Side.SELL]
    buys = [f for f in fills if f.side is Side.BUY]
    fees = sum((f.fee_usd or f.fee) for f in fills)
    wins = [f for f in sells if f.realized_pnl_usd > 0]
    losses = [f for f in sells if f.realized_pnl_usd < 0]
    lines += [
        "WHOLE HONEST WINDOW (compounded)",
        f"  Agent flatten: ${start_eq:,.2f} -> ${end_eq:,.2f}  ({(end_eq / start_eq - 1) * 100:+.2f}%)  maxDD {dd:.2%}",
        f"  BTC B&H same window: ${start_eq:,.2f} -> ${bh_end:,.2f}  ({(bh_end / start_eq - 1) * 100:+.2f}%)  maxDD {bh_dd:.2%}",
        f"  Cash sit-out: $0.00",
        f"  Tickets {len(fills)} (buys {len(buys)}, sells {len(sells)})  "
        f"wins {len(wins)} / losses {len(losses)}  fees ${fees:,.2f}  "
        f"realized ${sum(f.realized_pnl_usd for f in sells):,.2f}",
        f"  Halt days: {len(loop.halt_dates)}"
        + (f" — {', '.join(sorted(loop.halt_dates))}" if loop.halt_dates else ""),
        "",
        f"{'fold':<36} {'agent%':>8} {'btc%':>8} {'edge':>8} {'dd':>7} {'buys':>5} {'wins':>5} {'loss':>5} {'fees':>8}",
    ]

    keep_votes = 0
    kill_votes = 0
    for a, b, label in bounds:
        rows = slice_eq(a, b)
        ff = slice_fills(a, b)
        if not rows:
            lines.append(f"{label:<36} {'n/a':>8}")
            continue
        s0, s1 = rows[0][1], rows[-1][1]
        agent_pct = (s1 / s0 - 1.0) if s0 else 0.0
        fold_btc = [(t, px) for t, px in btc_path if a <= t <= b]
        bh = bh_equity(fold_btc, s0, fee, slip)
        btc_pct = (bh[-1] / s0 - 1.0) if bh and s0 else 0.0
        edge = agent_pct - btc_pct
        dd = max_drawdown([r[1] for r in rows])
        b_n = sum(1 for f in ff if f.side is Side.BUY)
        s_n = [f for f in ff if f.side is Side.SELL]
        w = sum(1 for f in s_n if f.realized_pnl_usd > 0)
        lo = sum(1 for f in s_n if f.realized_pnl_usd < 0)
        fee_s = sum((f.fee_usd or f.fee) for f in ff)
        lines.append(
            f"{label:<36} {agent_pct*100:7.2f}% {btc_pct*100:7.2f}% {edge*100:7.2f}% "
            f"{dd*100:6.2f}% {b_n:5d} {w:5d} {lo:5d} ${fee_s:7.2f}"
        )
        if agent_pct > 0 and edge >= 0:
            keep_votes += 1
        elif agent_pct < 0 and edge < 0:
            kill_votes += 1

    lines += [
        "",
        "VERDICT (frozen brain, this tape only)",
    ]
    whole_pct = (end_eq / start_eq - 1.0) if start_eq else 0.0
    bh_pct = (bh_end / start_eq - 1.0) if start_eq else 0.0
    if len(closes) < 60:
        lines.append("  SAMPLE TOO THIN to keep or kill. Need more than two months of honest 4h tape.")
    if len(wins) == 0 and whole_pct > 0:
        lines.append(
            "  KEEP THE GATE, NOT THE TRIGGER. Flatten is green because RISK_OFF/SMA200 sat out "
            "a crash, not because Donchian closed winners. Realized P&L on sells is red. "
            "Open seats are unmarked luck until they exit. Do not arm."
        )
    elif whole_pct > 0 and whole_pct >= bh_pct and kill_votes == 0 and len(wins) > 0:
        lines.append("  KEEP the door. It made money on closed trades and was not just long-BTC.")
    elif whole_pct > 0 and whole_pct < bh_pct:
        lines.append(
            "  SIT OUT MORE / do not confuse a BTC bid with skill. "
            "Agent was green but lost to holding BTC after the same costs."
        )
    elif whole_pct <= 0:
        lines.append(
            "  DO NOT ARM. Frozen Donchian+regime lost money on the only honest window."
        )
    else:
        lines.append("  MIXED folds — do not arm. Do not optimize the window to make it pretty.")
    lines.append(
        f"  Fold votes (agent green AND beat BTC): keep {keep_votes}/{FOLDS}, "
        f"both-red {kill_votes}/{FOLDS}."
    )
    lines.append(
        "  This is not combinatorial purged CV. Parameters were not fit on F1 and tested on F2."
    )
    lines.append("  Live paper week (data/paper) was not written. No live orders.")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    p = argparse.ArgumentParser(description="Frozen-brain walk-forward. Isolated. No 8787.")
    p.add_argument("--skip-fetch", action="store_true")
    p.add_argument("--keep-state", action="store_true")
    p.add_argument(
        "--exit",
        dest="exit_kind",
        default="",
        help="Frozen A/B only: atr_trail. Default is config (donchian_10). Does not touch data/paper.",
    )
    args = p.parse_args(argv)

    inst = "walk_forward_atr" if args.exit_kind == "atr_trail" else "walk_forward"
    data_dir = (ROOT / "data" / inst).resolve()
    paper_dir = (ROOT / "data" / "paper").resolve()
    if data_dir == paper_dir:
        print("refusing: walk_forward dir equals live paper dir", file=sys.stderr)
        return 2

    now = datetime.now(timezone.utc)
    print(f"walk_forward data={data_dir} now={now.astimezone(CHICAGO).isoformat()}", flush=True)
    print("will not touch data/paper or bind 8787", flush=True)

    import ccxt

    ex = ccxt.kraken({"enableRateLimit": True, "timeout": 30000})
    cache_dir = (ROOT / "data" / "walk_forward" / "ohlcv")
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
    bars: dict = {}
    bars_4h: dict = {}
    for sym in UNIVERSE:
        on_kraken = True
        if markets:
            m = markets.get(sym)
            if m is None or not m.get("spot", False) or m.get("active") is False:
                on_kraken = False
        if not on_kraken and not (cache_dir / _safe_name(sym, "1d")).exists():
            print(f"SKIP {sym}: not an active Kraken spot", flush=True)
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
            print(f"SKIP {sym}: {exc}", flush=True)
            missing.append(sym)
            continue
        d1 = rows_to_bars(sym, "1d", d1_rows, now)
        h4 = rows_to_bars(sym, "4h", h4_rows, now)
        if len(d1) < 2:
            missing.append(sym)
            continue
        listed.append(sym)
        bars[sym] = d1
        bars_4h[sym] = h4

    if "BTC/USD" not in bars:
        print("BLOCKER: BTC/USD missing", file=sys.stderr)
        return 1

    try:
        walk_start, walk_end = honest_window(bars, bars_4h)
    except RuntimeError as exc:
        print("BLOCKER:", exc, file=sys.stderr)
        return 3

    print(
        f"honest walk {walk_start.isoformat()} -> {walk_end.isoformat()}  "
        f"listed={len(listed)} missing={missing}",
        flush=True,
    )

    snapshot = build_snapshot(bars, bars_4h, now)
    if not args.keep_state:
        wipe_instance_state(data_dir)
    cfg = load_replay_config(data_dir, inst)
    if args.exit_kind:
        cfg = replace(cfg, strategy=replace(cfg.strategy, exit_kind=args.exit_kind))
        print(f"A/B exit_kind={args.exit_kind} (paper book still donchian_10)", flush=True)
    loop = run_walk(cfg, snapshot, tuple(listed), walk_start, walk_end)
    report = collect_report(
        cfg, loop.store, loop, tuple(listed), tuple(missing), walk_start, walk_end, smoke=False
    )
    folds = score_folds(
        cfg=cfg,
        store=loop.store,
        loop=loop,
        bars=bars,
        walk_start=walk_start,
        walk_end=walk_end,
    )
    dest = data_dir / "WALK_FORWARD.txt"
    dest.write_text(
        "Agent 1 frozen-brain walk-forward. Paper only. Isolated data/walk_forward.\n"
        "Did not write data/paper. Did not bind 8787. Did not search parameters.\n\n"
        + folds
        + "\n========== TICKET DUMP ==========\n"
        + report,
        encoding="utf-8",
    )
    write_equity_csv(cfg.db_path(), data_dir / "equity.csv")
    print(folds, flush=True)
    print(f"wrote {dest}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
