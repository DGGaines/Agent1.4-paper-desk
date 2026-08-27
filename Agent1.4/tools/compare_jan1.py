"""Compare simple books on the same Jan 1–Aug 24 2026 paper window.

Isolated. Reads data/replay_jan1 only. Does not touch data/paper or 8787.
Not a parameter search. Not a new playbook. Same 80 bps + 5 bps slip as paper.
"""

from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

CT = ZoneInfo("America/Chicago")
ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "replay_jan1" / "ohlcv"
EQ = ROOT / "data" / "replay_jan1" / "equity.csv"
FEE = 0.008
SLIP = 0.0005
START = 5000.0
SMA4 = 50
SMA1 = 200
DON_IN = 20
DON_OUT = 10


def load_rows(name: str) -> list:
    raw = json.loads((CACHE / name).read_text(encoding="utf-8"))
    return raw["rows"]


def bars(name: str) -> list[tuple[datetime, float, float, float]]:
    out = []
    for r in load_rows(name):
        ts = datetime.fromtimestamp(r[0] / 1000, tz=timezone.utc)
        out.append((ts, float(r[2]), float(r[3]), float(r[4])))  # high, low, close
    return out


def buy_qty(cash: float, px: float) -> float:
    buy_px = px * (1.0 + SLIP)
    cost = buy_px * (1.0 + FEE)
    return cash / cost if cost > 0 else 0.0


def sell_val(qty: float, px: float) -> float:
    sell_px = px * (1.0 - SLIP)
    return qty * sell_px * (1.0 - FEE)


def mark_long(qty: float, px: float) -> float:
    return sell_val(qty, px)


def maxdd(eq: list[float]) -> float:
    peak = eq[0]
    worst = 0.0
    for x in eq:
        if x > peak:
            peak = x
        if peak > 0:
            worst = max(worst, (peak - x) / peak)
    return worst


def month_end(series: list[tuple[datetime, float]]) -> dict[str, float]:
    by = {}
    for t, v in series:
        by[t.astimezone(CT).strftime("%Y-%m")] = v
    return by


def timed_btc(
    days: list[tuple[datetime, float]],
    want_long: list[bool],
) -> tuple[list[float], int]:
    cash = START
    qty = 0.0
    eq = []
    flips = 0
    in_long = False
    for (t, px), long in zip(days, want_long):
        if long and not in_long:
            qty = buy_qty(cash, px)
            cash = 0.0
            in_long = True
            flips += 1
        elif (not long) and in_long:
            cash = sell_val(qty, px)
            qty = 0.0
            in_long = False
            flips += 1
        eq.append(cash + mark_long(qty, px) if in_long else cash)
    return eq, flips


def main() -> None:
    agent_eq = []
    with EQ.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            ts = datetime.fromisoformat(row["ts_utc"])
            agent_eq.append((ts, float(row["equity"])))
    start, end = agent_eq[0][0], agent_eq[-1][0]
    agent_vals = [v for _, v in agent_eq]

    btc = [(t, h, l, c) for t, h, l, c in bars("BTC_USD_1d.json") if t <= end]
    eth = [(t, h, l, c) for t, h, l, c in bars("ETH_USD_1d.json") if t <= end]
    h4 = [(t, h, l, c) for t, h, l, c in bars("BTC_USD_4h.json") if t <= end]

    days = [(t, c) for t, h, l, c in btc if start <= t <= end]
    eth_days = [(t, c) for t, h, l, c in eth if start <= t <= end]
    assert len(days) == len(agent_eq), (len(days), len(agent_eq))

    # --- BTC / ETH buy and hold ---
    btc_bh = [mark_long(buy_qty(START, days[0][1]), px) for _, px in days]
    eth_bh = [mark_long(buy_qty(START, eth_days[0][1]), px) for _, px in eth_days]

    # --- Cash ---
    cash = [START] * len(days)

    # --- 4h SMA50 gate as the trade (long BTC iff last 4h close > SMA50) ---
    gate_on = []
    h4_closes = [c for _, _, _, c in h4]
    for t, px in days:
        past = [(ht, hc) for (ht, _, _, hc) in h4 if ht <= t]
        if len(past) < SMA4:
            gate_on.append(False)
            continue
        closes = [hc for _, hc in past]
        sma = sum(closes[-SMA4:]) / SMA4
        gate_on.append(closes[-1] > sma)
    gate_eq, gate_flips = timed_btc(days, gate_on)

    # --- Daily SMA200: long iff close > SMA200 ---
    sma200_on = []
    all_c = [c for _, _, _, c in btc]
    t_index = {t: i for i, (t, _, _, _) in enumerate(btc)}
    for t, px in days:
        i = t_index[t]
        window = all_c[: i + 1]
        if len(window) < SMA1:
            sma200_on.append(False)
        else:
            sma200_on.append(window[-1] > sum(window[-SMA1:]) / SMA1)
    sma200_eq, sma200_flips = timed_btc(days, sma200_on)

    # --- Both gates: long BTC only when 4h SMA50 on AND daily SMA200 on ---
    both_on = [a and b for a, b in zip(gate_on, sma200_on)]
    both_eq, both_flips = timed_btc(days, both_on)

    # --- Donchian 20/10 on BTC only, SMA200, full $5k (no $250 cap). No 4h gate. ---
    d_cash, d_qty, d_eq = START, 0.0, []
    d_flips = 0
    highs = [h for _, h, _, _ in btc]
    lows = [l for _, _, l, _ in btc]
    closes = [c for _, _, _, c in btc]
    for t, px in days:
        i = t_index[t]
        long = d_qty > 0
        sma_ok = i + 1 >= SMA1 and closes[i] > sum(closes[i + 1 - SMA1 : i + 1]) / SMA1
        if not long:
            if i >= DON_IN and sma_ok:
                prior_high = max(highs[i - DON_IN : i])
                if closes[i] > prior_high:
                    d_qty = buy_qty(d_cash, px)
                    d_cash = 0.0
                    d_flips += 1
                    long = True
        else:
            exit_sma = i + 1 >= SMA1 and closes[i] < sum(closes[i + 1 - SMA1 : i + 1]) / SMA1
            exit_dc = i >= DON_OUT and closes[i] < min(lows[i - DON_OUT : i])
            if exit_sma or exit_dc:
                d_cash = sell_val(d_qty, px)
                d_qty = 0.0
                d_flips += 1
                long = False
        d_eq.append(d_cash + mark_long(d_qty, px) if long else d_cash)

    # --- Donchian 20/10 BTC full size, SMA200 AND 4h gate for entries ---
    g_cash, g_qty, g_eq = START, 0.0, []
    g_flips = 0
    for n, (t, px) in enumerate(days):
        i = t_index[t]
        long = g_qty > 0
        sma_ok = i + 1 >= SMA1 and closes[i] > sum(closes[i + 1 - SMA1 : i + 1]) / SMA1
        if not long:
            if i >= DON_IN and sma_ok and gate_on[n]:
                prior_high = max(highs[i - DON_IN : i])
                if closes[i] > prior_high:
                    g_qty = buy_qty(g_cash, px)
                    g_cash = 0.0
                    g_flips += 1
                    long = True
        else:
            exit_sma = i + 1 >= SMA1 and closes[i] < sum(closes[i + 1 - SMA1 : i + 1]) / SMA1
            exit_dc = i >= DON_OUT and closes[i] < min(lows[i - DON_OUT : i])
            if exit_sma or exit_dc:
                g_cash = sell_val(g_qty, px)
                g_qty = 0.0
                g_flips += 1
                long = False
        g_eq.append(g_cash + mark_long(g_qty, px) if long else g_cash)

    # --- Mean-reversion opposite turtle: buy 20-day low, sell 20-day high, BTC, full $5k ---
    m_cash, m_qty, m_eq = START, 0.0, []
    m_flips = 0
    for t, px in days:
        i = t_index[t]
        long = m_qty > 0
        if not long:
            if i >= DON_IN and closes[i] < min(lows[i - DON_IN : i]):
                m_qty = buy_qty(m_cash, px)
                m_cash = 0.0
                m_flips += 1
                long = True
        else:
            if i >= DON_IN and closes[i] > max(highs[i - DON_IN : i]):
                m_cash = sell_val(m_qty, px)
                m_qty = 0.0
                m_flips += 1
                long = False
        m_eq.append(m_cash + mark_long(m_qty, px) if long else m_cash)

    # --- Equal-weight hold of Kraken 1d names present at start ---
    names = sorted(p.name for p in CACHE.glob("*_1d.json"))
    ew_qty = {}
    share = START / len(names)
    for name in names:
        seq = [(t, c) for t, _, _, c in bars(name) if start <= t <= end]
        if not seq or seq[0][0] != start:
            # listed later: leave that share in cash
            continue
        ew_qty[name] = (buy_qty(share, seq[0][1]), {t: c for t, c in seq})
    ew = []
    leftover = START - share * len(ew_qty)
    for t, _ in days:
        total = leftover
        for q, pxmap in ew_qty.values():
            if t in pxmap:
                total += mark_long(q, pxmap[t])
            else:
                total += mark_long(q, list(pxmap.values())[0])
        ew.append(total)

    books = [
        ("Agent 1.4 Donchian 20/10 (18 names, $250 seats)", agent_vals, 13),
        ("Cash — do nothing", cash, 0),
        ("BTC buy-and-hold", btc_bh, 1),
        ("ETH buy-and-hold", eth_bh, 1),
        ("Equal-weight hold, cached 1d names", ew, len(ew_qty)),
        ("BTC timed by 4h SMA50 (the risk gate as the trade)", gate_eq, gate_flips),
        ("BTC timed by daily SMA200", sma200_eq, sma200_flips),
        ("BTC only when BOTH 4h SMA50 and daily SMA200 are on", both_eq, both_flips),
        ("Donchian 20/10 + SMA200 on BTC only, full $5k, no 4h gate", d_eq, d_flips),
        ("Donchian 20/10 + SMA200 on BTC only, full $5k, 4h gate on entries", g_eq, g_flips),
        ("Opposite turtle: buy 20-day low / sell 20-day high on BTC, full $5k", m_eq, m_flips),
    ]

    print(f"window {start.isoformat()} -> {end.isoformat()}  days={len(days)}")
    print(f"4h SMA50 ON days {sum(gate_on)}/{len(gate_on)}")
    print(f"daily SMA200 ON days {sum(sma200_on)}/{len(sma200_on)}")
    print(f"both ON days {sum(both_on)}/{len(both_on)}")
    print()
    ranked = sorted(books, key=lambda x: x[1][-1], reverse=True)
    print(f"{'book':<72} {'end':>10} {'chg':>8} {'maxDD':>8} {'flips':>6}")
    for name, eq, flips in ranked:
        chg = (eq[-1] / START - 1) * 100
        print(f"{name:<72} {eq[-1]:10.2f} {chg:7.2f}% {maxdd(eq)*100:7.2f}% {flips:6d}")

    print("\nMONTH-END")
    months = ["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06", "2026-07", "2026-08"]
    series_map = {name: month_end(list(zip([t for t, _ in days], eq))) for name, eq, _ in books}
    for m in months:
        bits = [f"{series_map[name].get(m, 0):.0f}" for name, _, _ in books]
        print(m, bits)

    # first/last gate flips
    print("\nGATE FLIPS (4h SMA50)")
    prev = None
    for (t, px), on in zip(days, gate_on):
        if prev is None or on != prev:
            print(t.astimezone(CT).strftime("%Y-%m-%d"), "ON" if on else "OFF", f"btc {px:.0f}")
            prev = on
    print("\nSMA200 FLIPS")
    prev = None
    for (t, px), on in zip(days, sma200_on):
        if prev is None or on != prev:
            print(t.astimezone(CT).strftime("%Y-%m-%d"), "ON" if on else "OFF", f"btc {px:.0f}")
            prev = on


if __name__ == "__main__":
    main()
