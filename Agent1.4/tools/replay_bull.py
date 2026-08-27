#!/usr/bin/env python3
"""Paper replay of the CURRENT 1.4 book across the 2023-2024 bull window.

Same engine, same frozen rules, same fill model as replay_jan1. The only
difference is the window and the tape it comes from.

Why a different tape: Kraken public 1d is last-720, which in Aug 2026 only
reaches Sept 2024. It cannot see 2023. Coinbase pages daily candles back to
2015, so daily bars here are Coinbase USD spot. BTC 4h for the RISK_OFF gate
is Coinbase 1h rolled into 4h (Coinbase has no 4h candle). No invented bars.

Isolated data/replay_bull. Does not touch data/paper or port 8787.
"""

from __future__ import annotations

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
from replay_jan1 import fetch_ohlcv_paged, resample_1h_to_4h
from replay_year import (
    CHICAGO,
    HOLE_REFUSE_HOURS,
    UNIVERSE,
    WARMUP_DAYS,
    _drop_prelisting,
    _safe_name,
    _save_rows,
    audit_cache,
    build_snapshot,
    collect_report,
    load_replay_config,
    max_drawdown,
    rows_to_bars,
    run_walk,
    wipe_instance_state,
    write_equity_csv,
    year_is_walkable,
)
from walk_forward import bh_equity, btc_closes

WALK_START = datetime(2023, 1, 1, 0, 0, tzinfo=CHICAGO).astimezone(timezone.utc)
WALK_END = datetime(2024, 12, 31, 23, 59, tzinfo=CHICAGO).astimezone(timezone.utc)
# SMA200 needs 200 closed daily bars before the first signal bar.
DAILY_SINCE = WALK_START - timedelta(days=WARMUP_DAYS + 40)
# btc_gate is 4h SMA50 = 50 bars * 4h. A month of lead is plenty.
FOURH_SINCE = WALK_START - timedelta(days=30)
FETCH_UNTIL = WALK_END + timedelta(days=2)


def coverage_table(rows: list[dict]) -> str:
    out = [
        f"Window {WALK_START.date()} -> {WALK_END.date()} UTC plus {WARMUP_DAYS}d SMA200 warmup.",
        "Daily bars are Coinbase USD spot (Kraken public 1d cannot reach 2023).",
        f"Walk refuses adjacent daily closes more than {HOLE_REFUSE_HOURS:.0f}h apart.",
        "",
        f"{'symbol':10} {'tf':3} {'n':>6} {'first_utc':16} {'last_utc':16} "
        f"{'max_gap_h':>9} {'walk_gap_h':>10} honest  notes",
    ]
    for r in rows:
        if r["n"] == 0:
            continue
        out.append(
            f"{r['symbol']:10} {r['tf']:3} {r['n']:6} {r['first_utc']:16} {r['last_utc']:16} "
            f"{r['max_gap_h']:9.1f} {r['max_gap_in_walk_h']:10.1f} "
            f"{'YES' if r['honest'] else 'NO':6} {r['gap_note']}"
        )
    d1 = [r for r in rows if r["tf"] == "1d" and r["n"] > 0]
    out.append("")
    out.append(f"1d names with an honest window: {sum(1 for r in d1 if r['honest'])}/{len(d1)}")
    return chr(10).join(out) + chr(10)


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    data_dir = (ROOT / "data" / "replay_bull").resolve()
    paper_dir = (ROOT / "data" / "paper").resolve()
    if data_dir == paper_dir:
        print("refusing: replay dir equals live paper dir", file=sys.stderr)
        return 2
    data_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = data_dir / "ohlcv"
    cache_dir.mkdir(parents=True, exist_ok=True)

    now = datetime.now(timezone.utc)
    print(f"replay_bull  data={data_dir}", flush=True)
    print(f"walk {WALK_START.isoformat()} -> {WALK_END.isoformat()}", flush=True)
    print(f"daily tape from {DAILY_SINCE.date()} for SMA200 warmup", flush=True)
    print("will not touch data/paper or bind 8787", flush=True)

    import ccxt

    coinbase = ccxt.coinbase({"enableRateLimit": True, "timeout": 30000})
    try:
        markets = coinbase.load_markets()
    except Exception as exc:
        print(f"coinbase load_markets failed: {exc}", file=sys.stderr)
        return 1

    print("paging Coinbase BTC/USD 1h, rolling to 4h for the RISK_OFF gate", flush=True)
    try:
        h1 = fetch_ohlcv_paged(coinbase, "BTC/USD", "1h", FOURH_SINCE, FETCH_UNTIL)
    except Exception as exc:
        print(f"BLOCKER: coinbase 1h failed: {exc}", file=sys.stderr)
        return 1
    btc_4h_rows = resample_1h_to_4h(h1)
    print(f"  Coinbase 1h {len(h1)} -> 4h {len(btc_4h_rows)}", flush=True)
    if len(btc_4h_rows) < 80:
        print(f"BLOCKER: BTC 4h only {len(btc_4h_rows)} bars", file=sys.stderr)
        return 3
    _save_rows(
        cache_dir / _safe_name("BTC/USD", "4h"),
        "BTC/USD",
        "4h",
        btc_4h_rows,
        extra={"source": "coinbase_1h_resampled_4h"},
    )

    missing: list[str] = []
    listed: list[str] = []
    bars: dict = {}
    bars_4h: dict = {}
    for sym in UNIVERSE:
        if sym not in markets:
            print(f"SKIP {sym}: not a Coinbase USD spot pair", flush=True)
            missing.append(sym)
            continue
        print(f"fetch {sym} 1d ...", flush=True)
        try:
            rows = fetch_ohlcv_paged(coinbase, sym, "1d", DAILY_SINCE, FETCH_UNTIL)
        except Exception as exc:
            print(f"SKIP {sym}: {exc}", flush=True)
            missing.append(sym)
            continue
        rows = _drop_prelisting(sym, rows)
        in_walk = [r for r in rows if WALK_START.timestamp() * 1000 <= r[0] <= WALK_END.timestamp() * 1000]
        if len(rows) < 200 or len(in_walk) < 30:
            print(
                f"SKIP {sym}: {len(rows)} daily bars, {len(in_walk)} inside the window "
                f"— not enough for SMA200. No invented bars.",
                flush=True,
            )
            missing.append(sym)
            continue
        _save_rows(
            cache_dir / _safe_name(sym, "1d"),
            sym,
            "1d",
            rows,
            extra={"source": "coinbase_1d"},
        )
        d1 = rows_to_bars(sym, "1d", rows, now)
        listed.append(sym)
        bars[sym] = d1
        if sym == "BTC/USD":
            bars_4h[sym] = rows_to_bars(sym, "4h", btc_4h_rows, now)

    if "BTC/USD" not in bars:
        print("BLOCKER: BTC/USD 1d missing", file=sys.stderr)
        return 1

    audit = audit_cache(cache_dir, WALK_START, WALK_END)
    cover = coverage_table(audit)
    print(cover, flush=True)
    (data_dir / "COVERAGE.txt").write_text(cover, encoding="utf-8")
    ok, why = year_is_walkable(audit)
    if not ok:
        print(f"BLOCKER: {why}", file=sys.stderr)
        return 3
    print(why, flush=True)

    snapshot = build_snapshot(bars, bars_4h, now)
    print(
        f"snapshot symbols={len(snapshot.bars)} btc_4h={len(snapshot.btc_4h_bars)} missing={missing}",
        flush=True,
    )

    wipe_instance_state(data_dir)
    cfg = load_replay_config(data_dir, "replay_bull")
    listed_t = tuple(listed)
    loop = run_walk(cfg, snapshot, listed_t, WALK_START, WALK_END)
    closes = sorted(
        {
            b.close_time
            for seq in snapshot.bars.values()
            for b in seq
            if b.closed and WALK_START <= b.close_time <= WALK_END
        }
    )
    walk_end = closes[-1] if closes else WALK_END
    report = collect_report(
        cfg, loop.store, loop, listed_t, tuple(missing), WALK_START, walk_end, smoke=False
    )

    eq_path = [(t, px) for t, px in btc_closes(bars) if WALK_START <= t <= walk_end]
    bh = bh_equity(eq_path, cfg.account.starting_equity, cfg.fee_rate(), cfg.slip_rate())
    bh_end = bh[-1] if bh else cfg.account.starting_equity
    bh_dd = max_drawdown(bh)
    fills = loop.store.load_fills()
    buys = [f for f in fills if f.side is Side.BUY]
    sells = [f for f in fills if f.side is Side.SELL]

    caveat = (
        "CAVEATS\n"
        "- Same frozen rules as the running paper book: $5k, 15 seats, $250, 8% halt, "
        f"{cfg.risk.max_new_entries_per_bar} new seat per closed day, Donchian 20/10 + SMA200, "
        f"sit at {cfg.risk.sit_drawdown_pct:.0%} off the peak.\n"
        f"- Daily bars are Coinbase USD spot. Kraken public 1d is last-720 and cannot reach 2023.\n"
        "- BTC 4h RISK_OFF tape is coinbase_1h_resampled_4h (Coinbase has no 4h candle).\n"
        "- The walk stamps venue=kraken. Some of these names were not on Kraken in 2023.\n"
        "- Daily fills are the day's close ± slip, 80 bps taker. Not a live queue.\n"
        "- Names without 200 daily bars before their first signal were skipped, not faked.\n"
        "- Did not write data/paper. Did not bind 8787.\n"
        f"- BTC buy-and-hold same window: ${cfg.account.starting_equity:,.2f} -> ${bh_end:,.2f} "
        f"({(bh_end / cfg.account.starting_equity - 1) * 100:+.2f}%) maxDD {bh_dd:.2%}.\n"
        f"- Tickets this walk: {len(fills)} (buys {len(buys)}, sells {len(sells)}).\n"
    )
    out = (
        "Agent 1.4 — if launched 1 Jan 2023 (Chicago), run through 31 Dec 2024\n"
        "Paper only. Isolated data/replay_bull.\n\n"
        + caveat
        + "\n========== WALK NUMBERS ==========\n"
        + report
    )
    report_path = data_dir / "REPORT.txt"
    report_path.write_text(out, encoding="utf-8")
    write_equity_csv(cfg.db_path(), data_dir / "equity.csv")
    print(out)
    print(f"wrote {report_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
