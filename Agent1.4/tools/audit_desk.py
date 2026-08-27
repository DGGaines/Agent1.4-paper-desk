"""Accuracy audit of the running paper desk.

A green pytest only proves the code does what a test says. This asks a
different question: is the number on the screen true?

Two kinds of check, both against the live desk:
  OUTSIDE  — refetch Kraken (and Coinbase) here, independently of the desk,
             and compare. A stale or mangled print fails.
  ARITHMETIC — the desk's own numbers must add up to each other.

A check that could not run reports UNPROVEN and exits 1. Silence is not a pass.
N/A means there is nothing of that kind on this book (no ledger paste file).

Read-only. Cannot trade. Cannot start a book.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

DESK = "http://127.0.0.1:8787/api/state"
UA = {"User-Agent": "Agent1-audit/1.4 (read-only)"}

PRICE_DRIFT_BPS = 60.0      # same venue, seconds apart
CROSS_VENUE_BPS = 150.0     # Kraken vs Coinbase, same coin
PCT_TOL = 0.0025            # 25 bps on a 24h percentage
CENT = 0.011

rows: list[tuple[str, str, str]] = []


def check(ok: bool, kind: str, name: str, detail: str) -> bool:
    rows.append(("PASS" if ok else "FAIL", f"{kind} | {name}", detail))
    return ok


def unproven(kind: str, name: str, detail: str) -> None:
    """Could not be checked but should have been. Not proven is not passing."""
    rows.append(("UNPROVEN", f"{kind} | {name}", detail))


def na(kind: str, name: str, detail: str) -> None:
    """Nothing on this book to check — a ledger paste file that does not exist."""
    rows.append(("N/A", f"{kind} | {name}", detail))


def get(url: str, timeout: float = 10.0):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def bps(a: float, b: float) -> float:
    if not b:
        return float("inf")
    return abs(a - b) / abs(b) * 10_000.0


KRAKEN_PAIR = {
    "BTC": "XXBTZUSD", "ETH": "XETHZUSD", "XRP": "XXRPZUSD", "SOL": "SOLUSD",
    "ADA": "ADAUSD", "DOGE": "XDGUSD", "LINK": "LINKUSD", "LTC": "XLTCZUSD",
    "XLM": "XXLMZUSD", "HBAR": "HBARUSD", "ENA": "ENAUSD", "PUMP": "PUMPUSD",
}


def kraken_last(pair: str) -> float | None:
    data = get(f"https://api.kraken.com/0/public/Ticker?pair={pair}")
    row = (data.get("result") or {}).get(pair) or {}
    try:
        return float((row.get("c") or [None])[0])
    except (TypeError, ValueError):
        return None


def kraken_24h(pair: str) -> float | None:
    """Last vs the 15-minute close 96 bars back. Same window CLOCKS.txt names."""
    data = get(f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=15")
    res = data.get("result") or {}
    bars = res.get(pair)
    if not isinstance(bars, list):
        bars = next((v for k, v in res.items() if k != "last" and isinstance(v, list)), [])
    closes = []
    for b in bars[-96:]:
        try:
            closes.append(float(b[4]))
        except (TypeError, ValueError, IndexError):
            continue
    if len(closes) < 96 or not closes[0]:
        return None
    last = kraken_last(pair)
    if last is None:
        return None
    return (last - closes[0]) / closes[0]


def coinbase_btc() -> float | None:
    try:
        tick = get("https://api.exchange.coinbase.com/products/BTC-USD/ticker")
        return float(tick.get("price"))
    except (OSError, ValueError, TypeError, KeyError, urllib.error.URLError):
        return None


def base_of(symbol: str) -> str:
    return str(symbol or "").split("/")[0].upper()


def audit(s: dict) -> None:
    tape = s.get("cube_tape") or {}
    jail = ((s.get("crypto_jail") or {}).get("inmates")) or []
    locked = {str(r.get("asset") or "").upper() for r in jail if r.get("asset")}

    # ---------- OUTSIDE: is the print the market's print? ----------
    for name in ("BTC", "ETH", "SOL"):
        cube = tape.get(name) or {}
        pair = KRAKEN_PAIR.get(name)
        desk_px = cube.get("price")
        if desk_px is None or not pair:
            unproven("OUTSIDE", f"{name} last", "desk has no cube for this coin")
            continue
        try:
            live = kraken_last(pair)
        except (OSError, ValueError, urllib.error.URLError) as exc:
            unproven("OUTSIDE", f"{name} last", f"Kraken unreachable: {exc}")
            continue
        if live is None:
            unproven("OUTSIDE", f"{name} last", "Kraken returned no last")
            continue
        d = bps(desk_px, live)
        check(d <= PRICE_DRIFT_BPS, "OUTSIDE", f"{name} last",
              f"desk {desk_px:,.4f} vs Kraken {live:,.4f} ({d:.1f} bps)")

        try:
            live_chg = kraken_24h(pair)
        except (OSError, ValueError, urllib.error.URLError):
            live_chg = None
        desk_chg = cube.get("change_pct")
        if live_chg is None or desk_chg is None:
            unproven("OUTSIDE", f"{name} 24h", "short tape")
        else:
            check(abs(live_chg - desk_chg) <= PCT_TOL, "OUTSIDE", f"{name} 24h",
                  f"desk {desk_chg * 100:+.2f}% vs recomputed {live_chg * 100:+.2f}%")

    btc_cube = (tape.get("BTC") or {}).get("price")
    cb = coinbase_btc()
    if btc_cube is None or cb is None:
        unproven("OUTSIDE", "BTC vs Coinbase", "no cross print")
    else:
        d = bps(btc_cube, cb)
        check(d <= CROSS_VENUE_BPS, "OUTSIDE", "BTC vs Coinbase",
              f"Kraken {btc_cube:,.2f} vs Coinbase {cb:,.2f} ({d:.1f} bps)")

    now = time.time()
    stalest = None
    for name, row in tape.items():
        age = now - float(row.get("as_of_unix") or 0)
        if stalest is None or age > stalest[1]:
            stalest = (name, age)
    if stalest is None:
        unproven("OUTSIDE", "tape freshness", "empty tape")
    else:
        check(stalest[1] <= 90, "OUTSIDE", "tape freshness",
              f"oldest cube {stalest[0]} {stalest[1]:.0f}s old (live under 90s)")

    hb = s.get("heartbeat_age_s")
    check(isinstance(hb, (int, float)) and 0 <= hb <= 180, "OUTSIDE", "heartbeat",
          f"{hb:.0f}s since the loop wrote" if isinstance(hb, (int, float)) else "no heartbeat")

    # ---------- ARITHMETIC: do the desk's own numbers add up? ----------
    flat = s.get("flatten_equity")
    day = s.get("day_pnl")
    day_pct = s.get("day_pnl_pct")
    if None in (flat, day, day_pct):
        unproven("ARITHMETIC", "day P&L", "missing fields")
    else:
        sod = flat - day
        want = (day / sod) if sod else 0.0
        check(abs(want - day_pct) < 1e-9, "ARITHMETIC", "day P&L",
              f"{day:+,.2f} on {sod:,.2f} = {want * 100:+.4f}% (desk {day_pct * 100:+.4f}%)")

    tr = s.get("treasury") or {}
    if tr.get("cash") is None or s.get("cash") is None:
        unproven("ARITHMETIC", "treasury cash", "missing fields")
    else:
        check(abs(tr["cash"] - s["cash"]) < CENT, "ARITHMETIC", "treasury cash",
              f"treasury {tr['cash']:,.2f} = book cash {s['cash']:,.2f}")

    seats = s.get("seats") or []
    if not seats:
        check(abs((flat or 0) - (s.get("cash") or 0)) < CENT, "ARITHMETIC", "flatten with no seats",
              f"flatten {flat:,.2f} = cash {s.get('cash', 0):,.2f}")
    else:
        check((flat or 0) >= (s.get("cash") or 0) - CENT, "ARITHMETIC", "flatten covers cash",
              f"flatten {flat:,.2f} vs cash {s.get('cash', 0):,.2f} + {len(seats)} seat(s)")

    # Slip is inside the fill price already. The screen must reconcile as
    # GROSS - FEES = AFTER FEES, then - TAX = ALL-IN.
    for label in ("today", "since_seed", "unrealized"):
        w = (s.get("costs") or {}).get(label) or {}
        g, f = w.get("gross_realized_pnl"), w.get("fees_usd")
        net, taxed = w.get("net_after_fees_slip"), w.get("net_after_if_live_tax")
        tax = w.get("if_live_tax_usd")
        if None in (g, f, net, taxed, tax):
            unproven("ARITHMETIC", f"costs {label}", "missing fields")
            continue
        ok = abs((g - f) - net) < CENT and abs((net - tax) - taxed) < CENT
        check(ok, "ARITHMETIC", f"costs {label}",
              f"gross {g:,.2f} - fees {f:,.2f} = {net:,.2f}, - tax {tax:,.2f} = {taxed:,.2f}")

    costs = s.get("costs") or {}
    since = (costs.get("since_seed") or {}).get("net_after_fees_slip")
    unreal = (costs.get("unrealized") or {}).get("net_after_fees_slip")
    seed = s.get("starting_equity")
    tr_alloc = (s.get("treasury") or {}).get("allocated")
    if None in (since, unreal, seed, flat):
        unproven("ARITHMETIC", "costs panel = equity", "missing fields")
    elif not s.get("flatten_complete"):
        unproven("ARITHMETIC", "costs panel = equity", "marks omitted from flatten")
    elif tr_alloc is not None and abs(tr_alloc - seed) > CENT:
        na("ARITHMETIC", "costs panel = equity", "deposits or sweeps moved the pile")
    else:
        want = flat - seed
        got = since + unreal
        check(abs(want - got) < 0.05, "ARITHMETIC", "costs panel = equity",
              f"since seed {since:,.2f} + unrealized {unreal:,.2f} = {got:,.2f} vs flatten - seed {want:,.2f}")

    led = s.get("ledger") or {}
    holds = led.get("holdings") or []
    if not led.get("configured") or not holds:
        na("ARITHMETIC", "ledger", "no ledger paste file")
    else:
        bad = []
        for h in holds:
            qty, pxv, usd = h.get("qty"), h.get("px"), h.get("usd")
            if None in (qty, pxv, usd):
                continue
            if abs(qty * pxv - usd) > max(CENT, abs(usd) * 1e-6):
                bad.append(f"{h.get('asset')} {qty} x {pxv} != {usd}")
        check(not bad, "ARITHMETIC", "ledger row = qty x last",
              "every row multiplies out" if not bad else "; ".join(bad))
        listed = led.get("listed_usd")
        total = sum(h.get("usd") or 0.0 for h in holds)
        if listed is None:
            unproven("ARITHMETIC", "ledger total", "unpriced bag")
        else:
            check(abs(listed - total) < 0.05, "ARITHMETIC", "ledger total",
                  f"rows {total:,.2f} = LEDGER TOTAL {listed:,.2f}")

    # ---------- ONE PRINT: every reader surface shows the same coin once ----------
    bad = []
    for w in s.get("watches") or []:
        c = tape.get(base_of(w.get("symbol"))) or {}
        if c.get("price") is not None and w.get("mid") != c.get("price"):
            bad.append(f"watch {w.get('symbol')} {w.get('mid')} vs {c.get('price')}")
        if c.get("change_pct") is not None and w.get("change_pct") != c.get("change_pct"):
            bad.append(f"watch% {w.get('symbol')}")
    for seat in seats:
        c = tape.get(base_of(seat.get("symbol"))) or {}
        if c.get("price") is not None and seat.get("mark") != c.get("price"):
            bad.append(f"seat {seat.get('symbol')} {seat.get('mark')} vs {c.get('price')}")
    for t in s.get("tickers") or []:
        c = tape.get(base_of(t.get("symbol"))) or {}
        if c.get("price") is not None and t.get("mid") != c.get("price"):
            bad.append(f"ticker {t.get('symbol')}")
    for h in holds:
        c = tape.get(str(h.get("asset") or "").upper()) or {}
        if c.get("price") is not None and h.get("px") is not None and h.get("px") != c.get("price"):
            bad.append(f"ledger {h.get('asset')} {h.get('px')} vs {c.get('price')}")
    check(not bad, "ONE PRINT", "same last everywhere",
          "tape, watches, seats, ticker, ledger agree" if not bad else "; ".join(bad[:6]))

    seen: dict[str, int] = {}
    for t in s.get("tickers") or []:
        b = base_of(t.get("symbol"))
        seen[b] = seen.get(b, 0) + 1
    dupes = [f"{k}×{v}" for k, v in seen.items() if v > 1]
    check(not dupes, "ONE PRINT", "no coin twice on the tape",
          "one row per coin" if not dupes else ", ".join(dupes))

    painted = sorted(locked & set(seen))
    check(not painted, "ONE PRINT", "jailed coins stay off the tape",
          "no inmate painted" if not painted else ", ".join(painted))

    # ---------- RULES: the loop's own gates, checked on the live book ----------
    total = s.get("seats_total")
    openn = s.get("seats_open")
    if total is None or openn is None:
        unproven("RULES", "seat count", "missing fields")
    else:
        check(openn == len(seats) and openn <= total, "RULES", "seat count",
              f"{openn} open of {total} (rows on the panel: {len(seats)})")

    bad_quote = [x.get("symbol") for x in seats
                 if str(x.get("symbol") or "").split("/")[-1].upper() not in ("USD", "USDT", "USDC")]
    check(not bad_quote, "RULES", "seats are spot USD",
          "every seat is a Kraken-sellable spot pair" if not bad_quote else ", ".join(map(str, bad_quote)))

    seat_bases = {base_of(x.get("symbol")) for x in seats}
    jailed_seats = sorted(seat_bases & locked)
    check(not jailed_seats, "RULES", "no seat is jailed",
          "no seat is locked out of Kraken" if not jailed_seats else ", ".join(jailed_seats))

    halt_pct = 0.08
    if day_pct is None or s.get("halted") is None:
        unproven("RULES", "daily halt gate", "missing fields")
    elif not s.get("flatten_complete"):
        unproven("RULES", "daily halt gate", "marks omitted from flatten")
    else:
        breached = day_pct <= -halt_pct
        ok = s["halted"] if breached else True
        check(ok, "RULES", "daily halt gate",
              f"day {day_pct * 100:+.2f}% vs -{halt_pct * 100:.0f}% limit, halt {'ON' if s['halted'] else 'OFF'}")

    alloc = tr.get("allocated")
    sit = s.get("sit_underwater")
    if alloc is None or sit is None or flat is None:
        unproven("RULES", "sit underwater", "missing fields")
    elif not s.get("flatten_complete"):
        na("RULES", "sit underwater", "incomplete flatten does not set the flag")
    else:
        want_sit = alloc > 0 and flat + 1e-9 < alloc * 0.99
        check(bool(sit) == bool(want_sit), "RULES", "sit underwater",
              f"flatten {flat:,.2f} vs pile {alloc:,.2f}, flag {'ON' if sit else 'OFF'}")

    check(str(s.get("mode", "")).lower() != "live", "RULES", "paper only",
          f"mode is {s.get('mode')}")

    # ---------- LABELS: a number with the wrong name is a lie ----------
    spark = s.get("equity_spark") or []
    if not spark:
        unproven("LABEL", "equity chart", "no scans stored yet")
    else:
        check(abs(spark[-1] - (flat or 0)) < 1.0, "LABEL", "equity chart",
              f"{len(spark)} scans, last point {spark[-1]:,.2f} = flatten {flat:,.2f}")

    venues = [v for v in (s.get("venues") or []) if v.get("alive") and v.get("price")]
    disagree = []
    for v in venues:
        line = v.get("spark") or []
        if line and abs(line[-1] - v["price"]) > max(0.01, v["price"] * 1e-6):
            disagree.append(str(v.get("name")))
    check(not disagree, "LABEL", "venue line ends on its own last",
          f"{len(venues)} live venue cube(s)" if not disagree else ", ".join(disagree))


def main() -> int:
    try:
        s = get(DESK, timeout=8.0)
    except (OSError, ValueError, urllib.error.URLError) as exc:
        print(f"FAIL  desk not answering on {DESK} — {exc}")
        return 1
    if not s.get("flatten_complete"):
        print("NOTE  flatten is incomplete (marks omitted) - equity checks are on a partial book")
    audit(s)
    width = max(len(name) for _, name, _ in rows)
    for status, name, detail in rows:
        print(f"{status.ljust(8)}  {name.ljust(width)}  {detail}")
    passed = sum(1 for r in rows if r[0] == "PASS")
    fails = sum(1 for r in rows if r[0] == "FAIL")
    unknown = sum(1 for r in rows if r[0] == "UNPROVEN")
    absent = sum(1 for r in rows if r[0] == "N/A")
    print(f"\n{passed} true, {fails} false, {unknown} unproven, {absent} not on this book")
    if unknown:
        print("A check that could not run is not a check that passed.")
    return 1 if (fails or unknown) else 0


if __name__ == "__main__":
    sys.exit(main())
