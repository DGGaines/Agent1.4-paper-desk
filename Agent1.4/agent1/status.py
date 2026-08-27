"""Localhost-only read-only desk. Cannot trade. Cannot enable live."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, quote, urlparse

from agent1.config import Config
from agent1.heartbeat import heartbeat_age_s
from agent1.uptime import view as uptime_view
from agent1.store.sqlite import Store
from agent1.risk.engine import (
    conservative_sell_px,
    deep_stop_floor,
    flatten_now,
    sit_floor as sit_floor_usd,
    sit_window_start,
)
from agent1.tax import if_live_tax_usd, load_tax_profile, net_tax_usd
from agent1.treasury.policy import costs_strip, snapshot as treasury_snapshot
from agent1.xmoney import ensure_profile as ensure_xmoney, kick_apy_refresh, view as xmoney_view
from agent1.jail import view as jail_view
from agent1.ledger import ensure_profile as ensure_ledger, view as ledger_view
from agent1.market.venues import cached as venue_cached, ice_dxy, kick as venue_kick
from agent1.types import (
    DeskState,
    MarketSnapshot,
    SeatRow,
    VenueRow,
    WatchRow,
)

STATIC = Path(__file__).resolve().parent / "static"
ROOT = Path(__file__).resolve().parents[1]


def _save_zip_path() -> Path | None:
    for p in (
        ROOT.parent / "public" / "Agent1.4.zip",
        Path("/workspace/public/Agent1.4.zip"),
        ROOT / "SAVE.zip",
    ):
        if p.is_file() and p.stat().st_size > 0:
            return p
    return None

_MACRO = (
    # name, cnbc symbol, unit, cme product id, primary source, fallback source
    ("DOW", ".DJI", "", None, None, "DJIA · CNBC relay · S&P has no public feed"),
    ("GOLD", "@GC.1", "/oz", 437, "COMEX GC · CME", "COMEX GC · CME blocked · CNBC relay"),
    ("SILVER", "@SI.1", "/oz", 458, "COMEX SI · CME", "COMEX SI · CME blocked · CNBC relay"),
    ("OIL", "@CL.1", "/bbl", 425, "NYMEX CL · CME", "NYMEX CL · CME blocked · CNBC relay"),
    ("USD", ".DXY", "DXY", None, None, "ICE DXY · ICE blocked · CNBC relay"),
)

# Same product, session bars. Last print stays on the named feed.
# Used only when the foreign last agrees with the cube print (see session_spark).
_YAHOO_CHART = {
    "DOW": "^DJI",
    "GOLD": "GC=F",
    "SILVER": "SI=F",
    "OIL": "CL=F",
    "USD": "DX-Y.NYB",
}
_SPARK_AGREE = 0.0075  # 75 bps — same session, not a mixed candle

_cme_blocked_until: dict[int, float] = {}
_cme_backoff: dict[int, float] = {}


def _cnbc_num(raw) -> float | None:
    if raw is None:
        return None
    s = str(raw).replace("%", "").replace("+", "").replace(",", "").replace("−", "-").strip()
    try:
        return float(s)
    except ValueError:
        return None


def _cnbc_quote(symbol: str) -> tuple[float | None, float | None, float | None, list[float]]:
    url = (
        "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol"
        f"?symbols={quote(symbol)}&requestMethod=quick&exthrs=1&noform=1&partnerId=2&output=json"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=6) as r:
        data = json.load(r)
    q = ((data.get("FormattedQuoteResult") or {}).get("FormattedQuote"))
    if isinstance(q, list):
        q = q[0] if q else {}
    if not isinstance(q, dict) or str(q.get("code")) == "1":
        return None, None, None, []
    price = _cnbc_num(q.get("last"))
    change_usd = _cnbc_num(q.get("change"))
    change_pct = _cnbc_num(q.get("change_pct"))
    if change_pct is not None:
        change_pct = change_pct / 100.0
    seed: list[float] = []
    for key in ("previous_day_closing", "open", "last"):
        n = _cnbc_num(q.get(key))
        if n is not None and (not seed or seed[-1] != n):
            seed.append(n)
    return price, change_usd, change_pct, seed


def _cme_front(product_id: int, label: str) -> tuple[float | None, float | None, float | None, str | None]:
    until = float(_cme_blocked_until.get(product_id) or 0.0)
    if time.time() < until:
        return None, None, None, None
    url = f"https://www.cmegroup.com/CmeWS/mvc/Quotes/Future/{product_id}/G"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json", "Referer": "https://www.cmegroup.com/"},
    )
    try:
        with urllib.request.urlopen(req, timeout=6) as r:
            raw = r.read().decode("utf-8", errors="replace")
    except (OSError, urllib.error.HTTPError, urllib.error.URLError):
        b = float(_cme_backoff.get(product_id) or 30.0)
        _cme_backoff[product_id] = min(15 * 60.0, b * 2)
        _cme_blocked_until[product_id] = time.time() + _cme_backoff[product_id]
        return None, None, None, None
    if "blocked" in raw.lower() or "scraping" in raw.lower():
        b = float(_cme_backoff.get(product_id) or 30.0)
        _cme_backoff[product_id] = min(15 * 60.0, b * 2)
        _cme_blocked_until[product_id] = time.time() + _cme_backoff[product_id]
        return None, None, None, None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        b = float(_cme_backoff.get(product_id) or 30.0)
        _cme_backoff[product_id] = min(15 * 60.0, b * 2)
        _cme_blocked_until[product_id] = time.time() + _cme_backoff[product_id]
        return None, None, None, None
    quotes = data.get("quotes") or []
    q = next((row for row in quotes if _cnbc_num(row.get("last")) is not None), quotes[0] if quotes else {})
    price = _cnbc_num(q.get("last"))
    if price is None:
        return None, None, None, None
    prior = _cnbc_num(q.get("priorSettle")) or _cnbc_num(q.get("previousSettle"))
    change_usd = _cnbc_num(q.get("change"))
    if change_usd is None and prior is not None:
        change_usd = price - prior
    chg = (change_usd / prior) if prior else 0.0
    _cme_backoff[product_id] = 30.0
    _cme_blocked_until[product_id] = 0.0
    return price, change_usd, chg, label


def _macro_refresh() -> None:
    now = time.time()
    with _macro_lock:
        prev_by = {r["name"]: r for r in _macro_cache["rows"]}
    rows = []
    try:
        for name, symbol, unit, cme_id, primary_src, fallback_src in _MACRO:
            price = None
            chg = None
            change_usd = None
            spark: list[float] = []
            seed: list[float] = []
            source = fallback_src
            feed = "cnbc"
            try:
                if name == "USD":
                    try:
                        ip, iu, ic, isrc = ice_dxy()
                    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError, urllib.error.HTTPError, urllib.error.URLError):
                        ip = iu = ic = isrc = None
                    if ip is not None:
                        price, change_usd, chg, source, feed = ip, iu, ic, isrc, "ice"
                elif cme_id is not None:
                    price, change_usd, chg, src = _cme_front(int(cme_id), str(primary_src))
                    if src:
                        source = src
                        feed = "cme"
                if price is None:
                    price, change_usd, chg, seed = _cnbc_quote(symbol)
                    source = fallback_src
                    feed = "cnbc"
                elif not seed and change_usd is not None and price is not None:
                    seed = [price - change_usd, price]
            except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError, urllib.error.HTTPError, urllib.error.URLError):
                if price is None:
                    try:
                        price, change_usd, chg, seed = _cnbc_quote(symbol)
                        source = fallback_src
                        feed = "cnbc"
                    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError, urllib.error.HTTPError, urllib.error.URLError):
                        price = None
                        seed = []
            prev = prev_by.get(name)
            if price is None and prev and prev.get("price") is not None:
                age = now - float(prev.get("as_of_unix") or 0)
                status = "down" if age > 300 else ("stale" if age > 90 else prev.get("feed_status") or "stale")
                rows.append({**prev, "feed_status": status})
                continue
            if price is None:
                continue
            key = name + ":" + feed
            if prev and prev.get("feed") and prev.get("feed") != feed:
                _macro_spark.pop(key, None)
                seed = seed or ([price - (change_usd or 0), price] if price is not None else [])
            foreign: list[float] = []
            ysym = _YAHOO_CHART.get(name)
            if ysym:
                try:
                    foreign = _yahoo_closes(ysym)
                except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError, urllib.error.HTTPError, urllib.error.URLError, IndexError):
                    foreign = []
            spark = session_spark(price, seed, foreign)
            if len(spark) < 8:
                spark = _spark_roll(key, price, seed)
            else:
                _macro_spark[key] = list(spark)
            rows.append({
                "name": name,
                "price": price,
                "change_pct": chg,
                "change_usd": change_usd,
                "unit": unit,
                "spark": spark,
                "source": source,
                "feed": feed,
                "feed_status": "live" if feed in {"cme", "ice"} else "relay",
                "as_of_unix": now,
            })
        with _macro_lock:
            if rows:
                _macro_cache["rows"] = rows
                if any(r.get("as_of_unix") == now for r in rows):
                    _macro_cache["ts"] = now
    finally:
        with _macro_lock:
            _macro_cache["busy"] = False


_macro_spark: dict[str, list[float]] = {}


def _spark_roll(key: str, price: float | None, seed: list[float]) -> list[float]:
    line = list(_macro_spark.get(key) or [])
    if len(line) < 2 and seed:
        line = [x for x in seed if x is not None]
    if price is not None and (not line or abs(line[-1] - price) > 1e-12):
        line.append(price)
    line = line[-48:]
    _macro_spark[key] = line
    return line if len(line) >= 2 else (seed if len(seed) >= 2 else line)


def session_spark(price: float | None, seed: list[float], foreign: list[float]) -> list[float]:
    """Session line for a cube.

    Last print stays on the named feed. Foreign closes are used only when they
    agree with that print (≤ 75 bps) — same product, not a mixed candle. A
    disagreeing or short tape falls back to the named feed's own seed.
    """
    if price is not None and len(foreign) >= 8:
        last = float(foreign[-1])
        if last > 0 and abs(last - float(price)) / last <= _SPARK_AGREE:
            line = [float(x) for x in foreign if x is not None][-48:]
            line[-1] = float(price)
            return line
    line = [float(x) for x in seed if x is not None]
    if price is not None and (not line or abs(line[-1] - float(price)) > 1e-12):
        line.append(float(price))
    return line[-48:]


_yahoo_lock = threading.Lock()
_yahoo_cache: dict[str, tuple[float, list[float]]] = {}


def _yahoo_fetch(symbol: str, interval: str, span: str) -> list[float]:
    url = (
        "https://query1.finance.yahoo.com/v8/finance/chart/"
        f"{quote(symbol)}?interval={interval}&range={span}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=8) as r:
        data = json.load(r)
    res = ((data.get("chart") or {}).get("result") or [{}])[0]
    closes = (((res.get("indicators") or {}).get("quote") or [{}])[0].get("close")) or []
    out: list[float] = []
    for x in closes:
        try:
            n = float(x)
        except (TypeError, ValueError):
            continue
        if n > 0:
            out.append(n)
    return out[-48:]


def _yahoo_closes(symbol: str) -> list[float]:
    now = time.time()
    with _yahoo_lock:
        hit = _yahoo_cache.get(symbol)
        if hit and now - hit[0] < 120.0 and len(hit[1]) >= 8:
            return list(hit[1])
    closes = _yahoo_fetch(symbol, "15m", "1d")
    if len(closes) < 8:
        closes = _yahoo_fetch(symbol, "1h", "5d")
    if len(closes) >= 8:
        with _yahoo_lock:
            _yahoo_cache[symbol] = (now, closes)
    return closes


_macro_lock = threading.Lock()
_macro_cache = {"ts": 0.0, "rows": [], "busy": False}


_KRAKEN_PAIR = {
    "BTC": "XXBTZUSD",
    "ETH": "XETHZUSD",
    "XRP": "XXRPZUSD",
    "SOL": "SOLUSD",
    "ADA": "ADAUSD",
    "DOGE": "XDGUSD",
    "LINK": "LINKUSD",
    "LTC": "XLTCZUSD",
    "XLM": "XXLMZUSD",
    "HBAR": "HBARUSD",
    "ENA": "ENAUSD",
    "PUMP": "PUMPUSD",
}
_cube_lock = threading.Lock()
_cube_cache = {"ts": 0.0, "rows": {}, "busy": False, "extra": set()}


def _kraken_num(v) -> float | None:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


_ohlc_lock = threading.Lock()
_ohlc_cache: dict[str, tuple[float, list[float]]] = {}


def _kraken_ohlc(pair: str) -> list[float]:
    now = time.time()
    with _ohlc_lock:
        hit = _ohlc_cache.get(pair)
        if hit and now - hit[0] < 120.0 and len(hit[1]) >= 2:
            return list(hit[1])
    url = f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=15"
    req = urllib.request.Request(url, headers={"User-Agent": "Agent1-desk/1.4 (read-only marks)"})
    with urllib.request.urlopen(req, timeout=6) as r:
        data = json.load(r)
    res = data.get("result") or {}
    bars = res.get(pair)
    if not isinstance(bars, list):
        bars = next((v for k, v in res.items() if k != "last" and isinstance(v, list)), [])
    closes: list[float] = []
    for b in bars[-96:]:
        if not isinstance(b, (list, tuple)) or len(b) < 5:
            continue
        c = _kraken_num(b[4])
        if c is not None:
            closes.append(c)
    if len(closes) >= 2:
        with _ohlc_lock:
            _ohlc_cache[pair] = (now, closes)
    return closes


def _kraken_tape() -> dict:
    url = "https://api.kraken.com/0/public/Ticker"
    req = urllib.request.Request(url, headers={"User-Agent": "Agent1-desk/1.4 (read-only marks)"})
    with urllib.request.urlopen(req, timeout=8) as r:
        data = json.load(r)
    result = data.get("result") or {}
    extras: tuple[str, ...]
    with _cube_lock:
        extras = tuple(sorted(_cube_cache["extra"]))
    wanted = dict(_KRAKEN_PAIR)
    for name in extras:
        wanted.setdefault(name, name + "USD")
    rows = {}
    for name, pair in wanted.items():
        row = result.get(pair)
        if not row:
            continue
        price = _kraken_num((row.get("c") or [None])[0])
        open_px = _kraken_num(row.get("o"))
        if price is None:
            continue
        spark: list[float] = []
        try:
            spark = _kraken_ohlc(pair)
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError, urllib.error.HTTPError, urllib.error.URLError):
            spark = []
        if len(spark) >= 2:
            spark = spark[:-1] + [price]
        else:
            spark = []
        chg = None
        change_usd = None
        if len(spark) >= 96 and spark[0]:
            chg = (price - spark[0]) / spark[0]
            change_usd = price - spark[0]
        rows[name] = {
            "name": name,
            "price": price,
            "change_pct": chg,
            "change_usd": change_usd,
            "spark": spark,
            "source": "Kraken · " + pair + " · 24h",
            "feed": "kraken",
            "alive": True,
            "as_of_unix": time.time(),
            "feed_status": "live",
        }
    return rows


def _cube_refresh() -> None:
    try:
        rows = _kraken_tape()
        with _cube_lock:
            prev = dict(_cube_cache["rows"])
            if rows:
                prev.update(rows)
                _cube_cache["rows"] = prev
                _cube_cache["ts"] = time.time()
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError, urllib.error.HTTPError, urllib.error.URLError):
        pass
    finally:
        with _cube_lock:
            _cube_cache["busy"] = False


def _cube_print(tape: dict, base: str) -> tuple[float | None, float | None, tuple[float, ...]]:
    """One Kraken last + 24h for a named coin. Blank if that cube is not in yet."""
    name = "".join(c for c in str(base or "").upper() if c.isalnum())[:12]
    row = (tape or {}).get(name) or {}
    last = row.get("price")
    try:
        last = float(last) if last is not None else None
    except (TypeError, ValueError):
        last = None
    if last is None or last != last or last <= 0:
        last = None
    chg = row.get("change_pct")
    try:
        chg = float(chg) if chg is not None else None
    except (TypeError, ValueError):
        chg = None
    if chg is not None and (chg != chg or abs(chg) == float("inf")):
        chg = None
    spark = tuple(x for x in (row.get("spark") or ()) if isinstance(x, (int, float)))
    if len(spark) < 2:
        spark = ()
    return last, chg, spark


def cube_tape() -> dict:
    with _cube_lock:
        rows = dict(_cube_cache["rows"])
        ts = float(_cube_cache["ts"] or 0.0)
        stale = time.time() - ts > 20
    if stale:
        _kick(_cube_lock, _cube_cache, _cube_refresh, "cube-quotes")
    age = time.time() - ts if ts else 1e9
    if age <= 90:
        status = "live"
    elif age <= 300:
        status = "stale"
    else:
        status = "down"
    out = {}
    for name, row in rows.items():
        item = dict(row)
        item["feed_status"] = status
        item["as_of_unix"] = ts
        item["alive"] = status == "live"
        out[name] = item
    return out


def want_cube(base: str) -> dict:
    name = "".join(c for c in base.upper() if c.isalnum())[:12]
    if len(name) < 2:
        return {}
    with _cube_lock:
        hit = dict(_cube_cache["rows"].get(name) or {})
        if name not in _KRAKEN_PAIR:
            extras = _cube_cache["extra"]
            if name not in extras and len(extras) < 80:
                extras.add(name)
        missing = name not in _cube_cache["rows"]
        stale = time.time() - _cube_cache["ts"] > 20
    if missing or stale:
        _kick(_cube_lock, _cube_cache, _cube_refresh, "cube-quotes")
    return hit


def macro_quotes() -> list[dict]:
    with _macro_lock:
        rows = list(_macro_cache["rows"])
        stale = time.time() - _macro_cache["ts"] > 60
        busy = _macro_cache["busy"]
    if stale:
        _kick(_macro_lock, _macro_cache, _macro_refresh, "macro-quotes")
    return rows




def _peer_loopback(ip: str) -> bool:
    return ip in {"127.0.0.1", "::1", "::ffff:127.0.0.1"}


def _local_host_header(host: str) -> bool:
    """DNS-rebinding: loopback peer with a foreign Host is not this desk."""
    raw = (host or "").strip().lower()
    if not raw:
        return False
    if raw.startswith("["):
        name = raw[1:].split("]", 1)[0]
        return name in {"::1", "127.0.0.1"}
    name = raw.split(":", 1)[0]
    return name in {"127.0.0.1", "localhost"}


def desk_state(
    cfg: Config,
    store: Store,
    now: datetime,
    snapshot: MarketSnapshot | None,
    btc_regime: str,
    btc_reason: str,
) -> DeskState:
    positions = store.load_positions()
    day = store.load_day()
    cash = store.load_cash()
    if cash is None:
        cash = cfg.account.starting_equity
    # The line the sizer is measured against, not the number that was in the
    # YAML the day this book was created. A deposit moves it; reading the config
    # constant made "% of start" wrong for every book that ever took one.
    try:
        starting = float(store.meta("sizing_allocated") or 0.0)
    except (TypeError, ValueError):
        starting = 0.0
    if starting <= 0.0:
        starting = cfg.account.starting_equity
    tax_profile = load_tax_profile(cfg)
    ensure_xmoney(cfg)
    ensure_ledger(cfg)
    marks = snapshot.marks if snapshot is not None else {}
    bases: set[str] = {"BTC", "ETH", "SOL"}
    for pos in positions:
        bases.add(pos.symbol.split("/")[0].upper())
    if snapshot is not None:
        for sym in snapshot.marks:
            bases.add(str(sym).split("/")[0].upper())
    for base in bases:
        want_cube(base)
    tape = cube_tape()
    seats: list[SeatRow] = []
    for pos in positions:
        mark = marks.get(pos.symbol)
        mid = mark.mid if mark is not None else None
        base = pos.symbol.split("/")[0].upper()
        last, chg, _cube_spark = _cube_print(tape, base)
        hold = (now - pos.entry_time).total_seconds() / 3600.0
        cost_fee = None
        cost_spread = None
        if_tax = None
        pnl = None
        if mark is not None:
            book = snapshot.books.get(pos.symbol) if snapshot is not None else None
            exit_px = conservative_sell_px(mark, book, cfg.slip_rate())
            pnl = (exit_px - pos.entry_price) / pos.entry_price if pos.entry_price else None
            cost_fee = pos.qty * exit_px * cfg.fee_rate()
            cost_spread = pos.qty * (mid - exit_px) if mid is not None else None
            proceeds = pos.qty * exit_px
            basis = pos.qty * pos.entry_price + pos.entry_fee
            est = proceeds - cost_fee - basis
            if_tax = if_live_tax_usd(est, hold * 3600.0, tax_profile)
        seats.append(
            SeatRow(
                symbol=pos.symbol,
                strategy=pos.strategy,
                entry=pos.entry_price,
                mark=last,
                pnl_pct=pnl,
                hold_hours=hold,
                cost_fee_usd=cost_fee,
                cost_spread_usd=cost_spread,
                if_live_tax_usd=if_tax,
                venue="kraken",
                change_pct=chg,
            )
        )
    sod = day.start_equity if day is not None else starting
    age = heartbeat_age_s(cfg.heartbeat_path(), now)
    age_s = age if age is not None else 1e9
    stale = age_s > cfg.instance.heartbeat_stale_seconds
    clock = uptime_view(cfg, now, age_s if age is not None else -1.0, stale)
    equity_spark = store.equity_spark(80)
    decisions = store.load_pair_decisions()
    archived_n = max(0, store.decision_count() - len(decisions))
    # venues from config + blacklist (bybit always OFF)
    venues: list[VenueRow] = []
    live_venues = venue_cached()
    seen: set[str] = set()
    alive_names: tuple[str, ...] = ()
    meta_venues = store.meta("venues_alive")
    if meta_venues:
        alive_names = tuple(x for x in meta_venues.split(",") if x)
    for name in cfg.exchanges:
        live = live_venues.get(name)
        if live:
            is_alive = bool(live.get("alive")) or name in alive_names
            venues.append(
                VenueRow(
                    name=name,
                    alive=is_alive,
                    blacklisted=False,
                    btc=live.get("price"),
                    price=live.get("price"),
                    change_pct=live.get("change_pct"),
                    change_usd=live.get("change_usd"),
                    spark=tuple(live.get("spark") or ()),
                    source=str(live.get("source") or ""),
                    quote=str(live.get("quote") or ""),
                    feed=str(live.get("feed") or name),
                    feed_status=str(live.get("feed_status") or "down"),
                    as_of_unix=float(live.get("as_of_unix") or 0.0),
                )
            )
        else:
            venues.append(
                VenueRow(
                    name=name,
                    alive=False,
                    blacklisted=False,
                    btc=None,
                    feed=name,
                    feed_status="down",
                )
            )
        seen.add(name)
    for name in cfg.blacklist:
        if name not in seen:
            venues.append(VenueRow(name=name, alive=False, blacklisted=True, btc=None, feed=name, feed_status="down"))

    watches: list[WatchRow] = []
    funding_rate = None
    funding_note = "no funding print"
    for base in ("BTC", "ETH", "SOL"):
        last, chg, spark_w = _cube_print(tape, base)
        sym = f"{base}/USD"
        if snapshot is not None:
            for q in cfg.universe.quote_fallback:
                cand = f"{base}/{q}"
                if cand in snapshot.marks or cand in snapshot.bars:
                    sym = cand
                    break
        watches.append(
            WatchRow(
                symbol=sym,
                mid=last,
                change_pct=chg,
                regime=btc_regime if base == "BTC" else "",
                spark=spark_w,
            )
        )
    if snapshot is not None and snapshot.funding:
        worst = max(snapshot.funding, key=lambda f: abs(f.rate))
        funding_rate = worst.rate
        funding_note = f"{worst.venue} {worst.symbol} {worst.rate:.4%} / 8h"
    preserve = (store.meta("capital_mode") or "normal") == "preserve"
    halted = bool(day.halted) if day else False
    books = snapshot.books if snapshot is not None else {}
    flat = flatten_now(positions, marks, cash, cfg.slip_rate(), cfg.fee_rate(), books=books)
    shown = flat.equity
    events = store.load_treasury_events()
    # The year, netted — losers cancel winners. Summing the per-ticket estimates
    # would tax every green trade and forgive none of the red ones.
    tax_ytd = net_tax_usd(
        *store.realized_by_holding(now.astimezone(timezone.utc).year), tax_profile
    )
    treas = treasury_snapshot(
        cfg=cfg,
        events=events,
        cash=cash,
        positions=positions,
        marks=marks,
        flatten=flat,
        halted=halted,
        if_live_tax_ytd=tax_ytd,
    )
    shown_jail = jail_view(cfg)
    jailed_syms = {
        str(row.get("symbol") or "").upper()
        for row in (shown_jail.get("inmates") or [])
        if row.get("symbol")
    }
    jailed_bases = {
        str(row.get("asset") or "").upper()
        for row in (shown_jail.get("inmates") or [])
        if row.get("asset")
    }
    tickers: list[WatchRow] = []
    seen_ticker: set[str] = set()
    if snapshot is not None:
        ranked = sorted(
            snapshot.marks,
            key=lambda s: (
                0 if str(s).endswith("/USD") else 1 if str(s).endswith("/USDT") else 2,
                str(s),
            ),
        )
        for sym in ranked:
            mark = snapshot.marks[sym]
            if mark is None:
                continue
            base = str(sym).split("/")[0].upper()
            if str(sym).upper() in jailed_syms or base in jailed_bases or base in seen_ticker:
                continue
            last, chg, spark_t = _cube_print(tape, base)
            seen_ticker.add(base)
            tickers.append(WatchRow(symbol=sym, mid=last, change_pct=chg, regime="", spark=spark_t))

    fills = store.load_fills()
    costs = costs_strip(
        fills=fills,
        positions=positions,
        marks=marks,
        now=now,
        cfg=cfg,
        tax_profile=tax_profile,
        books=books,
    )
    moved_raw = store.meta("money_moved_at")
    moved = None
    if moved_raw:
        try:
            moved = datetime.fromisoformat(moved_raw)
        except ValueError:
            moved = None
    since = sit_window_start(cfg, now, moved)
    peak = max(store.equity_peak_since(since) or 0.0, shown)
    if peak <= 0:
        peak = treas.allocated
    floor = sit_floor_usd(cfg, peak)
    hard_floor = deep_stop_floor(cfg, treas.allocated)
    return DeskState(
        instance=cfg.instance.name,
        mode=cfg.mode,
        as_of=now.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        heartbeat_age_s=age_s if age is not None else -1.0,
        flatten_equity=shown,
        cash=cash,
        starting_equity=starting,
        day_pnl=shown - sod,
        day_pnl_pct=(shown - sod) / sod if sod else 0.0,
        halted=bool(day.halted) if day else False,
        preserve=preserve,
        btc_regime=btc_regime,
        btc_regime_reason=btc_reason,
        equity_spark=equity_spark,
        seats=tuple(seats),
        decisions=decisions,
        venues_alive=alive_names,
        funding_note=funding_note,
        last_scan=store.meta("last_scan") or "—",
        universe_n=int(store.meta("universe_n") or 0),
        trades_today=day.trades_today if day else 0,
        stale=stale,
        preserve_reason=store.meta("capital_reason") or "",
        watches=tuple(watches),
        venues=tuple(venues),
        funding_rate=funding_rate,
        reserve_usd=treas.reserve,
        seats_total=cfg.account.seats,
        # Free seats, not taken ones. `seats` is one row per open position, so
        # len(seats) is the exact opposite of what the desk footer claims.
        seats_open=max(0, cfg.account.seats - len(seats)),
        timeframe=cfg.timeframe,
        yesterday_lost=bool(day.yesterday_lost) if day else False,
        treasury=treas,
        costs=costs,
        tickers=tuple(tickers),
        x_money=xmoney_view(cfg, now),
        ledger=_ledger_state(cfg),
        uptime_s=clock.up_s,
        downtime_s=clock.down_s,
        uptime_live=clock.live,
        decisions_archived=archived_n,
        crypto_jail=shown_jail,
        flatten_complete=flat.complete,
        omitted_marks=flat.omitted_symbols,
        window_peak=peak,
        sit_floor=floor or 0.0,
        sit_window_days=cfg.risk.sit_window_days,
        deep_stop_floor=hard_floor or 0.0,
    )


def _ledger_state(cfg: Config):
    quotes = cube_tape()
    view0 = ledger_view(cfg, quotes)
    for h in view0.holdings:
        want_cube(h.asset)
    return view0


def _cost_json(w) -> dict:
    return {
        "fees_usd": w.fees_usd,
        "slip_usd": w.slip_usd,
        "if_live_tax_usd": w.if_live_tax_usd,
        "gross_realized_pnl": w.gross_realized_pnl,
        "net_after_fees_slip": w.net_after_fees_slip,
        "net_after_if_live_tax": w.net_after_if_live_tax,
    }


def desk_to_json(state: DeskState) -> dict:
    tape = cube_tape()
    return {
        "instance": state.instance,
        "mode": state.mode,
        "as_of": state.as_of,
        "heartbeat_age_s": state.heartbeat_age_s,
        "uptime_s": state.uptime_s,
        "downtime_s": state.downtime_s,
        "uptime_live": state.uptime_live,
        "flatten_equity": state.flatten_equity,
        "flatten_complete": state.flatten_complete,
        "omitted_marks": list(state.omitted_marks),
        "cash": state.cash,
        "starting_equity": state.starting_equity,
        "day_pnl": state.day_pnl,
        "day_pnl_pct": state.day_pnl_pct,
        "halted": state.halted,
        "preserve": state.preserve,
        "sit_underwater": bool(
            state.flatten_complete
            and state.sit_floor > 0
            and state.flatten_equity <= state.sit_floor + 1e-9
        ),
        "window_peak": state.window_peak,
        "sit_floor": state.sit_floor,
        "sit_window_days": state.sit_window_days,
        "deep_stop_floor": state.deep_stop_floor,
        "deep_stopped": bool(
            state.flatten_complete
            and state.deep_stop_floor > 0
            and state.flatten_equity <= state.deep_stop_floor + 1e-9
        ),
        "btc_regime": state.btc_regime,
        "btc_regime_reason": state.btc_regime_reason,
        "equity_spark": list(state.equity_spark),
        "seats": [
            {
                "symbol": s.symbol,
                "strategy": s.strategy,
                "entry": s.entry,
                "mark": s.mark,
                "pnl_pct": s.pnl_pct,
                "cost_fee_usd": s.cost_fee_usd,
                "cost_spread_usd": s.cost_spread_usd,
                "if_live_tax_usd": s.if_live_tax_usd,
                "venue": s.venue,
                "change_pct": s.change_pct,
                "spark": list((tape.get(s.symbol.split("/")[0].upper()) or {}).get("spark") or []),
            }
            for s in state.seats
        ],
        "decisions": [
            {
                "ts": d.as_of.strftime("%H:%M:%S"),
                "symbol": d.symbol,
                "regime": d.regime.value,
                "strategy": d.strategy,
                "action": d.action.value,
                "reason": d.reason,
            }
            for d in state.decisions
        ],
        "decisions_archived": int(state.decisions_archived or 0),
        "funding_note": state.funding_note,
        "funding_rate": state.funding_rate,
        "last_scan": state.last_scan,
        "universe_n": state.universe_n,
        "trades_today": state.trades_today,
        "stale": state.stale,
        "preserve_reason": state.preserve_reason,
        "watches": [
            {
                "symbol": w.symbol,
                "mid": w.mid,
                "change_pct": w.change_pct,
                "regime": w.regime,
                "spark": list(w.spark),
            }
            for w in state.watches
        ],
        "venues": [
            {
                "name": v.name,
                "alive": v.alive,
                "blacklisted": v.blacklisted,
                "btc": v.btc,
                "price": v.price if v.price is not None else v.btc,
                "change_pct": v.change_pct,
                "change_usd": v.change_usd,
                "spark": list(v.spark),
                "source": v.source,
                "quote": v.quote,
                "feed": v.feed or v.name,
                "feed_status": v.feed_status,
                "as_of_unix": v.as_of_unix,
            }
            for v in state.venues
        ],
        "reserve_usd": state.reserve_usd,
        "seats_total": state.seats_total,
        "seats_open": state.seats_open,
        "timeframe": state.timeframe,
        "yesterday_lost": state.yesterday_lost,
        "treasury": {
            "allocated": state.treasury.allocated,
            "cash": state.treasury.cash,
            "reserve": state.treasury.reserve,
            "in_seats": state.treasury.in_seats,
            "sweepable": state.treasury.sweepable,
            "last_deposit": state.treasury.last_deposit,
            "last_sweep": state.treasury.last_sweep,
            "seed_only": state.treasury.seed_only,
            "banner": state.treasury.banner,
            "reason": state.treasury.reason,
            "if_live_tax_ytd": state.treasury.if_live_tax_ytd,
            "withdraw_fee_usd": state.treasury.withdraw_fee_usd,
            "banked": state.treasury.banked,
            "rung_progress": state.treasury.rung_progress,
            "rung_goal": state.treasury.rung_goal,
            "rung_ready": state.treasury.rung_ready,
            "rung_note": state.treasury.rung_note,
        },
        "tickers": [
            {"symbol": t.symbol, "mid": t.mid, "change_pct": t.change_pct, "spark": list(t.spark)}
            for t in state.tickers
        ],
        "costs": {
            "empty": state.costs.empty,
            "empty_line": state.costs.empty_line,
            "law_line": state.costs.law_line,
            "today": _cost_json(state.costs.today),
            "since_seed": _cost_json(state.costs.since_seed),
            "unrealized": _cost_json(state.costs.unrealized),
        },
        "x_money": _xmoney_json(state.x_money),
        "ledger": _ledger_json(state.ledger),
        "crypto_jail": state.crypto_jail if isinstance(state.crypto_jail, dict) else {"inmates": [], "n": 0},
    }


def _xmoney_json(x) -> dict:
    if x is None:
        return {"configured": False}
    return {
        "configured": bool(x.configured),
        "principal_usd": x.principal_usd,
        "live_balance_usd": x.live_balance_usd,
        "this_hour_usd": x.this_hour_usd,
        "today_usd": x.today_usd,
        "this_month_usd": x.this_month_usd,
        "lifetime_usd": x.lifetime_usd,
        "daily_rate_usd": x.daily_rate_usd,
        "apy": x.apy,
        "apy_as_of": x.apy_as_of,
        "apy_source": x.apy_source,
        "snapshot_as_of": x.snapshot_as_of,
        "note": x.note,
        "per_second_usd": x.per_second_usd,
        "as_of_unix": x.as_of_unix,
        "hour_start_unix": x.hour_start_unix,
        "day_start_unix": x.day_start_unix,
        "month_start_unix": x.month_start_unix,
        "lifetime_at_snapshot_usd": x.lifetime_at_snapshot_usd,
        "month_posted_usd": x.month_posted_usd,
        "month_posted_as_of_unix": x.month_posted_as_of_unix,
    }



def _ledger_json(x) -> dict:
    if x is None:
        return {"configured": False, "holdings": []}
    return {
        "configured": bool(x.configured),
        "device": x.device,
        "total_usd": x.total_usd,
        "listed_usd": x.listed_usd,
        "home_total_usd": x.home_total_usd,
        "change_pct": x.change_pct,
        "shot_change_pct": getattr(x, "shot_change_pct", None),
        "day_usd": getattr(x, "day_usd", None),
        "assets_n": x.assets_n,
        "as_of": x.as_of,
        "note": x.note,
        "movers": [
            {
                "asset": h.asset,
                "px": h.px,
                "delta_usd": h.day_usd,
                "day_usd": h.day_usd,
                "usd": h.usd,
                "usd_at_shot": h.usd_at_shot,
            }
            for h in (x.movers or ())
        ],
        "holdings": [
            {
                "asset": h.asset,
                "qty": h.qty,
                "px": h.px,
                "usd": h.usd,
                "change_pct": h.change_pct,
                "usd_at_shot": h.usd_at_shot,
                "delta_usd": h.delta_usd,
                "day_usd": getattr(h, "day_usd", None),
            }
            for h in (x.holdings or ())
        ],
    }


class _Handler(BaseHTTPRequestHandler):
    source: Callable[[], DeskState]
    cfg: Config

    def log_message(self, fmt: str, *args) -> None:
        return

    def _forbidden(self, code: int, msg: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(msg.encode("utf-8"))

    def handle_one(self) -> None:
        ip = self.client_address[0]
        if not _peer_loopback(ip):
            self._forbidden(403, "loopback only")
            return
        if not _local_host_header(self.headers.get("Host") or ""):
            self._forbidden(403, "localhost host only")
            return
        if self.command != "GET":
            self._forbidden(405, "GET only — this desk cannot trade")
            return
        parsed = urlparse(self.path)
        path = parsed.path
        if path in {"/xmoney", "/xmoney.html"}:
            self._file(STATIC / "xmoney.html", "text/html; charset=utf-8")
            return
        if path in {"/", "/index.html", "/desk.html"}:
            self._file(STATIC / "desk.html", "text/html; charset=utf-8")
            return
        if path == "/desk.css":
            self._file(STATIC / "desk.css", "text/css; charset=utf-8")
            return
        if path == "/desk.js":
            self._file(STATIC / "desk.js", "application/javascript; charset=utf-8")
            return
        if path in {"/Agent1.4.zip", "/save.zip"}:
            z = _save_zip_path()
            if z is None:
                self._forbidden(404, "no save yet")
                return
            self._file(z, "application/zip", download_name="Agent1.4.zip")
            return
        if path == "/api/chart":
            base = (parse_qs(parsed.query).get("base") or [""])[0]
            body = json.dumps(want_cube(base)).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/state":
            venue_kick()
            payload = desk_to_json(self.source())
            payload["macro"] = macro_quotes()
            payload["cube_tape"] = cube_tape()
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self._forbidden(404, "not found")

    def do_GET(self) -> None:
        self.handle_one()

    def do_POST(self) -> None:
        self.handle_one()

    def do_PUT(self) -> None:
        self.handle_one()

    def do_DELETE(self) -> None:
        self.handle_one()

    def do_PATCH(self) -> None:
        self.handle_one()

    def _file(self, path: Path, ctype: str, download_name: str | None = None) -> None:
        try:
            data = path.read_bytes()
        except OSError:
            self._forbidden(404, "not found")
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        if download_name:
            self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            return


def make_handler(source: Callable[[], DeskState], cfg: Config):
    class Bound(_Handler):
        pass

    Bound.source = staticmethod(source)
    Bound.cfg = cfg
    return Bound


def _kick(lock, cache, target, name: str) -> None:
    with lock:
        if cache["busy"]:
            return
        cache["busy"] = True
    threading.Thread(target=target, name=name, daemon=True).start()


def start_status_thread(cfg: Config, source: Callable[[], DeskState]) -> ThreadingHTTPServer:
    handler = make_handler(source, cfg)
    httpd = ThreadingHTTPServer((cfg.status_host, cfg.status_port), handler)
    t = threading.Thread(target=httpd.serve_forever, name="agent1-desk", daemon=True)
    t.start()
    _kick(_macro_lock, _macro_cache, _macro_refresh, "macro-quotes")
    _kick(_cube_lock, _cube_cache, _cube_refresh, "cube-quotes")
    venue_kick()
    kick_apy_refresh()
    return httpd
