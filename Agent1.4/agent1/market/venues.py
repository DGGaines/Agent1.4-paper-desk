"""Named venue BTC last. One cube is one feed. Never mix books."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

import threading

UA = "Agent1-desk/1.4 (read-only marks)"
TTL = 20.0
STALE = 90.0
DOWN = 300.0

_cache: dict[str, Any] = {"ts": 0.0, "rows": {}, "busy": False}
_lock = threading.Lock()


def _n(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x > 0 else None


def _signed(v) -> float | None:
    """Prices must be > 0. Daily change can be down, flat, or up."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _get(url: str, timeout: float = 8.0) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def _spark(closes: list[float | None], fallback: float) -> list[float]:
    line = [c for c in closes if c is not None]
    if len(line) < 2:
        return []
    out = [round(c, 6) for c in line[-40:]]
    if fallback:
        out[-1] = round(fallback, 6)
    return out


def _pct_24h(price: float, closes: list[float | None], open_px: float | None) -> tuple[float | None, float | None]:
    """Same window on every venue: last print vs the hourly close 24 hours back.

    Session-open (Kraken `o`) is UTC midnight, not 24h — that mixed the cubes.
    Fall back to a venue's own 24h open only if the hourly tape is short.
    """
    prev = None
    line = [c for c in closes if c is not None]
    if len(line) >= 25:
        prev = line[-25]
    elif open_px:
        prev = open_px
    if prev is None or prev == 0:
        return None, None
    usd = price - prev
    return usd / prev, usd


def _kraken() -> dict | None:
    tick = _get("https://api.kraken.com/0/public/Ticker?pair=XXBTZUSD")
    t = ((tick.get("result") or {}).get("XXBTZUSD")) or {}
    price = _n((t.get("c") or [None])[0])
    open_px = _n(t.get("o"))
    if price is None:
        return None
    try:
        ohlc = _get("https://api.kraken.com/0/public/OHLC?pair=XXBTZUSD&interval=60")
        bars = ((ohlc.get("result") or {}).get("XXBTZUSD")) or []
        closes = [_n(b[4]) for b in bars if isinstance(b, (list, tuple)) and len(b) > 4]
    except (OSError, ValueError, KeyError, json.JSONDecodeError, urllib.error.URLError, urllib.error.HTTPError):
        closes = []
    change_pct, change_usd = _pct_24h(price, closes, open_px)
    return {
        "name": "kraken",
        "alive": True,
        "blacklisted": False,
        "btc": price,
        "price": price,
        "change_pct": change_pct,
        "change_usd": change_usd,
        "spark": _spark(closes, price),
        "source": "Kraken · BTC-USD",
        "quote": "BTC-USD",
        "feed": "kraken",
        "feed_status": "live",
        "as_of_unix": time.time(),
    }


def _coinbase() -> dict | None:
    tick = _get("https://api.exchange.coinbase.com/products/BTC-USD/ticker")
    stats = _get("https://api.exchange.coinbase.com/products/BTC-USD/stats")
    price = _n(tick.get("price")) or _n(stats.get("last"))
    open_px = _n(stats.get("open"))
    if price is None:
        return None
    try:
        raw = _get("https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=3600")
        bars = list(reversed(raw)) if isinstance(raw, list) else []
        closes = [_n(b[4]) for b in bars if isinstance(b, (list, tuple)) and len(b) > 4]
    except (OSError, ValueError, KeyError, json.JSONDecodeError, urllib.error.URLError, urllib.error.HTTPError, TypeError):
        closes = []
    change_pct, change_usd = _pct_24h(price, closes, open_px)
    return {
        "name": "coinbase",
        "alive": True,
        "blacklisted": False,
        "btc": price,
        "price": price,
        "change_pct": change_pct,
        "change_usd": change_usd,
        "spark": _spark(closes, price),
        "source": "Coinbase · BTC-USD",
        "quote": "BTC-USD",
        "feed": "coinbase",
        "feed_status": "live",
        "as_of_unix": time.time(),
    }


def _okx() -> dict | None:
    tick = _get("https://www.okx.com/api/v5/market/ticker?instId=BTC-USDT")
    row = (tick.get("data") or [{}])[0]
    price = _n(row.get("last"))
    open_px = _n(row.get("open24h"))
    if price is None:
        return None
    try:
        raw = _get("https://www.okx.com/api/v5/market/candles?instId=BTC-USDT&bar=1H&limit=40")
        bars = list(reversed(raw.get("data") or []))
        closes = [_n(b[4]) for b in bars if isinstance(b, (list, tuple)) and len(b) > 4]
    except (OSError, ValueError, KeyError, json.JSONDecodeError, urllib.error.URLError, urllib.error.HTTPError, TypeError):
        closes = []
    change_pct, change_usd = _pct_24h(price, closes, open_px)
    return {
        "name": "okx",
        "alive": True,
        "blacklisted": False,
        "btc": price,
        "price": price,
        "change_pct": change_pct,
        "change_usd": change_usd,
        "spark": _spark(closes, price),
        "source": "OKX · BTC-USDT",
        "quote": "BTC-USDT",
        "feed": "okx",
        "feed_status": "live",
        "as_of_unix": time.time(),
    }


def _kucoin() -> dict | None:
    tick = _get("https://api.kucoin.com/api/v1/market/orderbook/level1?symbol=BTC-USDT")
    data = tick.get("data") or {}
    price = _n(data.get("price"))
    if price is None:
        return None
    closes: list[float | None] = []
    try:
        raw = _get("https://api.kucoin.com/api/v1/market/candles?type=1hour&symbol=BTC-USDT")
        bars = list(reversed(raw.get("data") or []))
        closes = [_n(b[2]) for b in bars if isinstance(b, (list, tuple)) and len(b) > 2]
    except (OSError, ValueError, KeyError, json.JSONDecodeError, urllib.error.URLError, urllib.error.HTTPError, TypeError, IndexError):
        closes = []
    change_pct, change_usd = _pct_24h(price, closes, None)
    return {
        "name": "kucoin",
        "alive": True,
        "blacklisted": False,
        "btc": price,
        "price": price,
        "change_pct": change_pct,
        "change_usd": change_usd,
        "spark": _spark(closes, price),
        "source": "KuCoin · BTC-USDT",
        "quote": "BTC-USDT",
        "feed": "kucoin",
        "feed_status": "live",
        "as_of_unix": time.time(),
    }


def _gate() -> dict | None:
    raw = _get("https://api.gateio.ws/api/v4/spot/tickers?currency_pair=BTC_USDT")
    row = raw[0] if isinstance(raw, list) and raw else {}
    price = _n(row.get("last"))
    if price is None:
        return None
    closes: list[float | None] = []
    try:
        bars = _get("https://api.gateio.ws/api/v4/spot/candlesticks?currency_pair=BTC_USDT&interval=1h&limit=40")
        closes = [_n(b[2]) for b in bars if isinstance(b, (list, tuple)) and len(b) > 2]
    except (OSError, ValueError, KeyError, json.JSONDecodeError, urllib.error.URLError, urllib.error.HTTPError, TypeError, IndexError):
        closes = []
    change_pct, change_usd = _pct_24h(price, closes, None)
    return {
        "name": "gate",
        "alive": True,
        "blacklisted": False,
        "btc": price,
        "price": price,
        "change_pct": change_pct,
        "change_usd": change_usd,
        "spark": _spark(closes, price),
        "source": "Gate · BTC-USDT",
        "quote": "BTC-USDT",
        "feed": "gate",
        "feed_status": "live",
        "as_of_unix": time.time(),
    }


def _bitstamp() -> dict | None:
    tick = _get("https://www.bitstamp.net/api/v2/ticker/btcusd/")
    price = _n(tick.get("last"))
    if price is None:
        return None
    closes: list[float | None] = []
    try:
        raw = _get("https://www.bitstamp.net/api/v2/ohlc/btcusd/?step=3600&limit=40")
        bars = ((raw.get("data") or {}).get("ohlc")) or []
        closes = [_n(b.get("close")) for b in bars if isinstance(b, dict)]
    except (OSError, ValueError, KeyError, json.JSONDecodeError, urllib.error.URLError, urllib.error.HTTPError, TypeError, AttributeError):
        closes = []
    change_pct, change_usd = _pct_24h(price, closes, _n(tick.get("open")))
    return {
        "name": "bitstamp",
        "alive": True,
        "blacklisted": False,
        "btc": price,
        "price": price,
        "change_pct": change_pct,
        "change_usd": change_usd,
        "spark": _spark(closes, price),
        "source": "Bitstamp · BTC-USD",
        "quote": "BTC-USD",
        "feed": "bitstamp",
        "feed_status": "live",
        "as_of_unix": time.time(),
    }


def _bitfinex() -> dict | None:
    row = _get("https://api-pub.bitfinex.com/v2/ticker/tBTCUSD")
    if not isinstance(row, list) or len(row) < 7:
        return None
    price = _n(row[6])
    if price is None:
        return None
    daily_chg = _signed(row[4]) if len(row) > 4 else None
    rel = _signed(row[5]) if len(row) > 5 else None
    open_px = None
    if daily_chg is not None:
        prior = price - daily_chg
        if prior > 0:
            open_px = prior
    elif rel is not None and rel != -1:
        prior = price / (1.0 + rel)
        if prior > 0:
            open_px = prior
    closes: list[float | None] = []
    try:
        raw = _get("https://api-pub.bitfinex.com/v2/candles/trade:1h:tBTCUSD/hist?limit=48")
        bars = list(raw) if isinstance(raw, list) else []
        bars.reverse()
        closes = [_n(b[2]) for b in bars if isinstance(b, (list, tuple)) and len(b) > 2]
    except (OSError, ValueError, KeyError, json.JSONDecodeError, urllib.error.URLError, urllib.error.HTTPError, TypeError, IndexError):
        closes = []
    change_pct, change_usd = _pct_24h(price, closes, open_px)
    return {
        "name": "bitfinex",
        "alive": True,
        "blacklisted": False,
        "btc": price,
        "price": price,
        "change_pct": change_pct,
        "change_usd": change_usd,
        "spark": _spark(closes, price),
        "source": "Bitfinex · BTC-USD",
        "quote": "BTC-USD",
        "feed": "bitfinex",
        "feed_status": "live",
        "as_of_unix": time.time(),
    }


_FETCH = {
    "kraken": _kraken,
    "coinbase": _coinbase,
    "okx": _okx,
    "kucoin": _kucoin,
    "gate": _gate,
    "bitstamp": _bitstamp,
    "bitfinex": _bitfinex,
}

_EMPTY = {
    "kraken": {"name": "kraken", "alive": False, "blacklisted": False, "btc": None, "price": None, "change_pct": None, "change_usd": None, "spark": [], "source": "Kraken · BTC-USD", "quote": "BTC-USD", "feed": "kraken", "feed_status": "down", "as_of_unix": 0.0},
    "coinbase": {"name": "coinbase", "alive": False, "blacklisted": False, "btc": None, "price": None, "change_pct": None, "change_usd": None, "spark": [], "source": "Coinbase · BTC-USD", "quote": "BTC-USD", "feed": "coinbase", "feed_status": "down", "as_of_unix": 0.0},
    "okx": {"name": "okx", "alive": False, "blacklisted": False, "btc": None, "price": None, "change_pct": None, "change_usd": None, "spark": [], "source": "OKX · BTC-USDT", "quote": "BTC-USDT", "feed": "okx", "feed_status": "down", "as_of_unix": 0.0},
    "kucoin": {"name": "kucoin", "alive": False, "blacklisted": False, "btc": None, "price": None, "change_pct": None, "change_usd": None, "spark": [], "source": "KuCoin · BTC-USDT", "quote": "BTC-USDT", "feed": "kucoin", "feed_status": "down", "as_of_unix": 0.0},
    "gate": {"name": "gate", "alive": False, "blacklisted": False, "btc": None, "price": None, "change_pct": None, "change_usd": None, "spark": [], "source": "Gate · BTC-USDT", "quote": "BTC-USDT", "feed": "gate", "feed_status": "down", "as_of_unix": 0.0},
    "bitstamp": {"name": "bitstamp", "alive": False, "blacklisted": False, "btc": None, "price": None, "change_pct": None, "change_usd": None, "spark": [], "source": "Bitstamp · BTC-USD", "quote": "BTC-USD", "feed": "bitstamp", "feed_status": "down", "as_of_unix": 0.0},
    "bitfinex": {"name": "bitfinex", "alive": False, "blacklisted": False, "btc": None, "price": None, "change_pct": None, "change_usd": None, "spark": [], "source": "Bitfinex · BTC-USD", "quote": "BTC-USD", "feed": "bitfinex", "feed_status": "down", "as_of_unix": 0.0},
}


def cached() -> dict[str, dict]:
    return dict(_cache["rows"] or {})


def kick() -> None:
    now = time.time()
    with _lock:
        if now - float(_cache["ts"]) < TTL and _cache["rows"]:
            return
        if _cache["busy"]:
            return
        _cache["busy"] = True

    def _run() -> None:
        try:
            refresh()
        finally:
            with _lock:
                _cache["busy"] = False

    threading.Thread(target=_run, name="venue-quotes", daemon=True).start()


def refresh() -> dict[str, dict]:
    now = time.time()
    if now - float(_cache["ts"]) < TTL and _cache["rows"]:
        return dict(_cache["rows"])
    rows = dict(_cache["rows"] or {})
    fresh = False
    for name, fn in _FETCH.items():
        try:
            hit = fn()
        except (OSError, ValueError, KeyError, json.JSONDecodeError, urllib.error.URLError, urllib.error.HTTPError, TypeError, IndexError):
            hit = None
        if hit:
            rows[name] = hit
            fresh = True
            continue
        prev = rows.get(name) or _EMPTY[name]
        if prev.get("price") is not None:
            age = now - float(prev.get("as_of_unix") or 0)
            if age > DOWN:
                status = "down"
            elif age > STALE:
                status = "stale"
            else:
                status = prev.get("feed_status") or "live"
            rows[name] = {**prev, "alive": status == "live", "feed_status": status}
        else:
            rows[name] = dict(_EMPTY[name])
    _cache["rows"] = rows
    if fresh:
        _cache["ts"] = now
    return dict(rows)


def ice_dxy() -> tuple[float | None, float | None, float | None, str | None]:
    url = "https://www.theice.com/marketdata/DelayedMarkets.shtml?getQuotes=&productId=194&hubId=403"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=6) as r:
        raw = r.read().decode("utf-8", errors="replace")
    if raw.lstrip().startswith("<") or "cloudflare" in raw.lower() or "access denied" in raw.lower():
        return None, None, None, None
    data = json.loads(raw)
    q = (data.get("quotes") or [data])[0]
    price = _n(q.get("last") or q.get("lastPrice"))
    if price is None:
        return None, None, None, None
    change_usd = _signed(q.get("change"))
    if change_usd is None:
        return price, None, None, "ICE · DXY"
    prior = price - change_usd
    chg = (change_usd / prior) if prior else None
    return price, change_usd, chg, "ICE · DXY"
