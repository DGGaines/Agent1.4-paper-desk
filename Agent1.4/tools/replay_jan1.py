#!/usr/bin/env python3
"""Paper replay of the CURRENT 1.4 book from 1 Jan 2026 CT through the last closed day.

Isolated data/replay_jan1. Does not touch data/paper or port 8787.

Kraken public 4h is last-720 (~120 days), so BTC 4h SMA50 for Jan–Apr is
Coinbase 1h rolled into 4h (Coinbase has no 4h candle). Daily fills stay
Kraken 1d last-720. No invented bars.
"""

from __future__ import annotations

import shutil
import sys
import time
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
    _merge_rows,
    _safe_name,
    _save_rows,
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
from walk_forward import bh_equity, btc_closes

WALK_START = datetime(2026, 1, 1, 0, 0, tzinfo=CHICAGO).astimezone(timezone.utc)
FOURH_SINCE = datetime(2025, 11, 1, 0, 0, tzinfo=timezone.utc)


def fetch_ohlcv_paged(ex, symbol: str, tf: str, since: datetime, until: datetime) -> list:
    out: list = []
    cursor = int(since.timestamp() * 1000)
    end_ms = int(until.timestamp() * 1000)
    for _ in range(200):
        batch = ex.fetch_ohlcv(symbol, timeframe=tf, since=cursor, limit=300)
        if not batch:
            break
        out.extend(batch)
        nxt = int(batch[-1][0]) + 1
        if nxt <= cursor:
            break
        cursor = nxt
        if cursor >= end_ms or len(batch) < 2:
            break
        time.sleep(max(0.2, (getattr(ex, "rateLimit", 200) or 200) / 1000.0))
    by: dict[int, list] = {}
    for row in out:
        try:
            ms = int(row[0])
        except (TypeError, ValueError, IndexError):
            continue
        if ms > end_ms:
            continue
        by[ms] = [ms, row[1], row[2], row[3], row[4], row[5] if len(row) > 5 else 0]
    return [by[k] for k in sorted(by)]


def resample_1h_to_4h(rows: list) -> list:
    """UTC 4h buckets from 1h candles. Drop the last bucket if it has fewer than 4 hours."""
    buckets: dict[int, list] = {}
    counts: dict[int, int] = {}
    four_ms = 4 * 3600 * 1000
    for row in rows:
        try:
            ms = int(row[0])
            o, h, l, c = float(row[1]), float(row[2]), float(row[3]), float(row[4])
            v = float(row[5] or 0) if len(row) > 5 else 0.0
        except (TypeError, ValueError, IndexError):
            continue
        ts = (ms // four_ms) * four_ms
        if ts not in buckets:
            buckets[ts] = [ts, o, h, l, c, v]
            counts[ts] = 1
        else:
            b = buckets[ts]
            b[2] = max(b[2], h)
            b[3] = min(b[3], l)
            b[4] = c
            b[5] += v
            counts[ts] += 1
    keys = sorted(buckets)
    if keys and counts.get(keys[-1], 0) < 4:
        keys = keys[:-1]
    return [buckets[k] for k in keys]


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    data_dir = (ROOT / "data" / "replay_jan1").resolve()
    paper_dir = (ROOT / "data" / "paper").resolve()
    if data_dir == paper_dir:
        print("refusing: replay dir equals live paper dir", file=sys.stderr)
        return 2
    data_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = data_dir / "ohlcv"
    cache_dir.mkdir(parents=True, exist_ok=True)

    wf_cache = ROOT / "data" / "walk_forward" / "ohlcv"
    if wf_cache.is_dir():
        for src in wf_cache.glob("*.json"):
            dst = cache_dir / src.name
            if not dst.exists():
                shutil.copy2(src, dst)

    now = datetime.now(timezone.utc)
    print(f"replay_jan1  data={data_dir}", flush=True)
    print(f"walk {WALK_START.isoformat()} -> last closed 1d  (now {now.isoformat()})", flush=True)
    print("will not touch data/paper or bind 8787", flush=True)

    import ccxt

    kraken = ccxt.kraken({"enableRateLimit": True, "timeout": 30000})
    coinbase = ccxt.coinbase({"enableRateLimit": True, "timeout": 30000})
    try:
        markets = kraken.load_markets()
    except Exception as exc:
        print(f"kraken load_markets failed: {exc}", file=sys.stderr)
        return 1

    print("paging Coinbase BTC/USD 1h, rolling to 4h for RISK_OFF (Kraken 4h cannot reach Jan 2026)", flush=True)
    btc_4h_rows: list = []
    fourh_source = ""
    try:
        h1 = fetch_ohlcv_paged(coinbase, "BTC/USD", "1h", FOURH_SINCE, now)
        btc_4h_rows = resample_1h_to_4h(h1)
        fourh_source = "coinbase_1h_resampled_4h"
        print(f"  Coinbase 1h {len(h1)} -> 4h {len(btc_4h_rows)}", flush=True)
    except Exception as exc:
        print(f"coinbase 1h failed: {exc}", flush=True)
    if len(btc_4h_rows) < 80:
        print("falling back to OKX BTC/USDT 4h", flush=True)
        try:
            okx = ccxt.okx({"enableRateLimit": True, "timeout": 30000})
            btc_4h_rows = fetch_ohlcv_paged(okx, "BTC/USDT", "4h", FOURH_SINCE, now)
            fourh_source = "okx_btcusdt_4h"
        except Exception as exc:
            print(f"okx 4h failed: {exc}", file=sys.stderr)
            return 1
    if len(btc_4h_rows) < 80:
        print(f"BLOCKER: BTC 4h only {len(btc_4h_rows)} bars", file=sys.stderr)
        return 3
    _save_rows(
        cache_dir / _safe_name("BTC/USD", "4h"),
        "BTC/USD",
        "4h",
        btc_4h_rows,
        extra={"source": fourh_source},
    )
    first_4 = datetime.fromtimestamp(btc_4h_rows[0][0] / 1000, tz=timezone.utc)
    last_4 = datetime.fromtimestamp(btc_4h_rows[-1][0] / 1000, tz=timezone.utc)
    print(f"  BTC 4h {len(btc_4h_rows)} bars {first_4.date()} -> {last_4.date()}", flush=True)

    missing: list[str] = []
    listed: list[str] = []
    bars: dict = {}
    bars_4h: dict = {}
    for sym in UNIVERSE:
        m = markets.get(sym)
        if m is None or not m.get("spot", False) or m.get("active") is False:
            if not (cache_dir / _safe_name(sym, "1d")).exists():
                print(f"SKIP {sym}: not Kraken spot", flush=True)
                missing.append(sym)
                continue
        print(f"fetch {sym} 1d ...", flush=True)
        try:
            d1_rows, _h4 = fetch_symbol_daily(kraken, sym, cache_dir)
        except Exception as exc:
            print(f"SKIP {sym}: {exc}", flush=True)
            missing.append(sym)
            continue
        if sym == "BTC/USD":
            _save_rows(
                cache_dir / _safe_name("BTC/USD", "4h"),
                "BTC/USD",
                "4h",
                btc_4h_rows,
                extra={"source": fourh_source},
            )
        d1 = rows_to_bars(sym, "1d", d1_rows, now)
        if len(d1) < 2:
            missing.append(sym)
            continue
        listed.append(sym)
        bars[sym] = d1
        if sym == "BTC/USD":
            bars_4h[sym] = rows_to_bars(sym, "4h", btc_4h_rows, now)
        else:
            bars_4h[sym] = rows_to_bars(
                sym, "4h", _drop_prelisting(sym, _load_rows(cache_dir / _safe_name(sym, "4h"), sym, "4h")), now
            )

    if "BTC/USD" not in bars:
        print("BLOCKER: BTC/USD 1d missing", file=sys.stderr)
        return 1

    snapshot = build_snapshot(bars, bars_4h, now)
    print(
        f"snapshot symbols={len(snapshot.bars)} btc_4h={len(snapshot.btc_4h_bars)} missing={missing}",
        flush=True,
    )

    wipe_instance_state(data_dir)
    cfg = load_replay_config(data_dir, "replay_jan1")
    listed_t = tuple(listed)
    loop = run_walk(cfg, snapshot, listed_t, WALK_START, None)
    closes = sorted(
        {
            b.close_time
            for seq in snapshot.bars.values()
            for b in seq
            if b.closed and b.close_time >= WALK_START
        }
    )
    walk_end = closes[-1] if closes else now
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
        f"{cfg.risk.max_new_entries_per_bar} new seat per closed day, Donchian 20/10 + SMA200.\n"
        "- Universe here is 18 Kraken names, not the live top-40 scan.\n"
        f"- BTC 4h RISK_OFF tape is {fourh_source} (Kraken public 4h only reaches ~120 days).\n"
        "- Daily fills are Kraken 1d close ± slip, 80 bps taker. Not a live queue.\n"
        "- HYPE is listed from 27 Jan 2026. No invented earlier bars.\n"
        "- Did not write data/paper. Did not bind 8787.\n"
        f"- BTC buy-and-hold same window: ${cfg.account.starting_equity:,.2f} -> ${bh_end:,.2f} "
        f"({(bh_end / cfg.account.starting_equity - 1) * 100:+.2f}%) maxDD {bh_dd:.2%}.\n"
        f"- Tickets this walk: {len(fills)} (buys {len(buys)}, sells {len(sells)}).\n"
    )
    out = (
        "Agent 1.4 — if launched 1 Jan 2026 (Chicago)\n"
        "Paper only. Isolated data/replay_jan1.\n\n"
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
