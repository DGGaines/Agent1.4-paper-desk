"""Public multi-exchange feed. FakeFeed for tests; CcxtFeed never places an order.

Dead tape is an error: all-venue failure raises VenueIOError, it does not
become an empty snapshot. Soft-ban is for transport / venue IO only —
never for BadSymbol or a single unknown pair. Marks require a finite
price > 0; funding is appended only when the rate is a real finite number.
"""

from __future__ import annotations

import json
import math
import statistics
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Protocol

from agent1.config import Config
from agent1.errors import ConfigError, VenueIOError
from agent1.market.candles import CandleCache, last_closed_open, only_closed, timeframe_delta
from agent1.market.universe import base_of, is_dead_base, is_leveraged_token, pick_quote, quote_allowed
from agent1.types import Bar, Book, Funding, Mark, MarketSnapshot


class MarketFeed(Protocol):
    def fetch_snapshot(self, symbols: tuple[str, ...], now: datetime, pulse: Callable[[], None] | None = None) -> MarketSnapshot: ...
    def list_kraken_spots(self) -> frozenset[str]: ...
    def top_volume_symbols(self, n: int) -> tuple[str, ...]: ...
    def venues_alive(self) -> tuple[str, ...]: ...
    def venue_btc(self) -> dict[str, float]: ...


class FakeFeed:
    """Injected in tests. No sockets."""

    def __init__(
        self,
        snapshot: MarketSnapshot,
        kraken_spots: frozenset[str] | None = None,
        top: tuple[str, ...] | None = None,
        alive: tuple[str, ...] = ("kraken", "coinbase"),
    ) -> None:
        self.snapshot = snapshot
        self.kraken_spots = kraken_spots or frozenset(snapshot.marks)
        self.top = tuple(snapshot.marks) if top is None else top
        self.alive = alive
        self._top_cache: tuple[str, ...] = ()
        self._venue_btc: dict[str, float] = {}

    def fetch_snapshot(self, symbols: tuple[str, ...], now: datetime, pulse: Callable[[], None] | None = None) -> MarketSnapshot:
        del symbols, now, pulse
        return self.snapshot

    def list_kraken_spots(self) -> frozenset[str]:
        return self.kraken_spots

    def top_volume_symbols(self, n: int) -> tuple[str, ...]:
        got = self.top[:n]
        if got:
            self._top_cache = got
            return got
        if self._top_cache:
            return self._top_cache[:n]
        raise VenueIOError(
            "universe",
            "top-volume empty and no last-good cache — dead tape, not a BTC-only scan",
        )

    def venues_alive(self) -> tuple[str, ...]:
        return self.alive

    def venue_btc(self) -> dict[str, float]:
        return dict(self._venue_btc)


class _SoftBan:
    def __init__(self) -> None:
        self.failures: int = 0
        self.until: float = 0.0

    def blocked(self) -> bool:
        return time.monotonic() < self.until

    def hit(self) -> None:
        self.failures += 1
        if self.failures >= 3:
            self.until = time.monotonic() + 15 * 60
            self.failures = 0

    def ok(self) -> None:
        self.failures = 0


def _median(xs: list[float]) -> float:
    if not xs:
        raise ValueError("median of empty")
    return float(statistics.median(xs))


def _finite_pos(value: Any) -> float | None:
    """A usable price: finite and strictly > 0. Skip 0 / NaN / inf. Do not invent 0.0."""
    if value is None:
        return None
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    if math.isfinite(x) and x > 0.0:
        return x
    return None


def _is_missing_symbol(exc: BaseException, ccxt_mod: Any) -> bool:
    """A venue not listing a pair is not a venue outage."""
    bad = getattr(ccxt_mod, "BadSymbol", None)
    if bad is not None and isinstance(exc, bad):
        return True
    msg = str(exc).lower()
    return "does not have market symbol" in msg or "bad symbol" in msg


def _soft_ban_hit(exc: BaseException, ccxt_mod: Any) -> bool:
    """hit() on BaseError/OSError/Timeout/JSON, never missing symbol."""
    if _is_missing_symbol(exc, ccxt_mod):
        return False
    return isinstance(exc, (ccxt_mod.BaseError, OSError, TimeoutError, json.JSONDecodeError))


def keep_listed_book(prev: Book | None, incoming: Book) -> Book:
    """Kraken's book stays; a later Kraken book replaces a non-Kraken book."""
    if prev is not None and prev.venue == "kraken" and incoming.venue != "kraken":
        return prev
    return incoming


def rank_top_bases(
    ranked: list[tuple[float, str]],
    n: int,
    quotes: tuple[str, ...],
) -> tuple[str, ...]:
    """One name per base. Highest quote-volume across every venue we actually heard."""
    by_base: dict[str, list[tuple[float, str]]] = {}
    for vol, sym in ranked:
        by_base.setdefault(base_of(sym), []).append((vol, sym))
    bases = sorted(by_base, key=lambda b: max(v for v, _ in by_base[b]), reverse=True)
    out: list[str] = []
    for base in bases:
        pick = pick_quote(base, (sym for _, sym in by_base[base]), quotes)
        if pick is None:
            continue
        out.append(pick)
        if len(out) >= n:
            break
    return tuple(out)


def _ccxt_bar(symbol: str, tf: str, row: list[Any], closed: bool) -> Bar | None:
    try:
        ms = int(row[0])
        o = _finite_pos(row[1])
        h = _finite_pos(row[2])
        lo = _finite_pos(row[3])
        c = _finite_pos(row[4])
        vol = float(row[5])
    except (TypeError, ValueError, IndexError):
        return None
    if o is None or h is None or lo is None or c is None:
        return None
    if not math.isfinite(vol) or vol < 0.0:
        return None
    open_time = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
    step = timeframe_delta(tf)
    return Bar(
        symbol=symbol,
        timeframe=tf,
        open_time=open_time,
        close_time=open_time + step,
        open=o,
        high=h,
        low=lo,
        close=c,
        volume=vol,
        closed=closed,
    )


class CcxtFeed:
    """Public REST only. Per-venue lock. Soft-ban a venue after repeated transport failures."""

    def __init__(self, cfg: Config) -> None:
        import ccxt  # local import keeps unit tests free to skip if unused

        self._cfg = cfg
        self._ccxt = ccxt
        self._locks: dict[str, threading.Lock] = {v: threading.Lock() for v in cfg.exchanges}
        self._bans: dict[str, _SoftBan] = {v: _SoftBan() for v in cfg.exchanges}
        self._ex: dict[str, Any] = {}
        self._candles = CandleCache()
        self._bar_cache: dict[tuple[str, str], tuple[Bar, ...]] = {}
        self._alive: set[str] = set()
        self._venue_btc: dict[str, float] = {}
        self._kraken_spots: frozenset[str] | None = None
        self._kraken_spots_on: str | None = None
        self._top_cache: tuple[str, ...] = ()
        for name in cfg.exchanges:
            if name.lower() in cfg.blacklist:
                continue
            klass = getattr(ccxt, name, None)
            if klass is None:
                continue
            # Public endpoints only. Empty credentials so env keys cannot attach.
            self._ex[name] = klass(
                {
                    "enableRateLimit": True,
                    "timeout": 15000,
                    "apiKey": "",
                    "secret": "",
                    "password": "",
                    "uid": "",
                }
            )
            ex = self._ex[name]
            if getattr(ex, "apiKey", "") or getattr(ex, "secret", ""):
                raise ConfigError(f"{name} feed constructed with credentials — public feed only")

    def venues_alive(self) -> tuple[str, ...]:
        return tuple(sorted(self._alive))

    def venue_btc(self) -> dict[str, float]:
        return dict(self._venue_btc)

    def list_kraken_spots(self, now: datetime | None = None) -> frozenset[str]:
        today = (now or datetime.now(timezone.utc)).date().isoformat()
        cached = getattr(self, "_kraken_spots", None)
        cached_on = getattr(self, "_kraken_spots_on", None)
        if cached is not None and cached_on == today:
            return cached
        ex = self._ex.get("kraken")
        if ex is None:
            self._kraken_spots = frozenset()
            self._kraken_spots_on = today
            return self._kraken_spots
        try:
            with self._locks["kraken"]:
                markets = ex.load_markets()
        except (self._ccxt.BaseError, OSError, TimeoutError, json.JSONDecodeError) as exc:
            raise VenueIOError("kraken", f"load_markets: {exc}") from exc
        spots: set[str] = set()
        for sym, m in markets.items():
            if not m.get("spot", False):
                continue
            if m.get("active") is False:
                continue
            if not quote_allowed(sym, self._cfg.universe.quote_fallback):
                continue
            spots.add(sym)
        self._kraken_spots = frozenset(spots)
        self._kraken_spots_on = today
        return self._kraken_spots

    def top_volume_symbols(self, n: int) -> tuple[str, ...]:
        """Hot names from every live venue. Kraken is the sell door, not the only tape."""
        ranked: list[tuple[float, str]] = []
        quotes = tuple(self._cfg.universe.quote_fallback)
        for venue, ex in self._ex.items():
            if self._bans[venue].blocked():
                continue
            try:
                with self._locks[venue]:
                    tickers = ex.fetch_tickers()
                self._bans[venue].ok()
                self._alive.add(venue)
            except (self._ccxt.BaseError, OSError, TimeoutError, json.JSONDecodeError) as exc:
                if _soft_ban_hit(exc, self._ccxt):
                    self._bans[venue].hit()
                continue
            for sym, row in tickers.items():
                if not quote_allowed(sym, quotes):
                    continue
                if is_dead_base(sym) or is_leveraged_token(sym):
                    continue
                vol = row.get("quoteVolume")
                if vol is None:
                    continue
                try:
                    ranked.append((float(vol), sym))
                except (TypeError, ValueError):
                    continue
        got = rank_top_bases(ranked, n, quotes)
        if got:
            self._top_cache = got
            return got
        cache = getattr(self, "_top_cache", ())
        if cache:
            return cache[:n]
        raise VenueIOError(
            "universe",
            "top-volume empty and no last-good cache — dead tape, not a BTC-only scan",
        )

    def fetch_snapshot(self, symbols: tuple[str, ...], now: datetime, pulse: Callable[[], None] | None = None) -> MarketSnapshot:
        """Pull marks/books/funding/OHLCV. All-venue death raises — never an empty lie.

        Do not pulse before we know tickers landed. A failed fetch must not
        keep PROCESS STALE from firing. Pulse during a long OHLCV walk so a
        live scan does not look dead mid-way.
        """
        marks: dict[str, Mark] = {}
        books: dict[str, Book] = {}
        funding: list[Funding] = []
        bars: dict[str, tuple[Bar, ...]] = {}
        bars_4h: dict[str, tuple[Bar, ...]] = {}
        needed = set(symbols)
        needed.update({"BTC/USD", "BTC/USDT", "ETH/USD", "ETH/USDT"})

        # Every venue's quote goes in one bucket and the median is taken once,
        # at the end. Folding venue-by-venue took a median of medians, which
        # weights whoever answered first: with three venues at 100, 101 and 130
        # the fold prints 100.75 and the honest median is 101.
        quotes: dict[str, list[float]] = {}
        seen_at: dict[str, list[str]] = {}
        ticker_ok = False
        last_ticker_err: str | None = None
        for venue, ex in self._ex.items():
            if self._bans[venue].blocked():
                continue
            try:
                self._pull_venue(venue, ex, needed, now, quotes, seen_at, books, funding)
                self._alive.add(venue)
                ticker_ok = True
            except VenueIOError as exc:
                last_ticker_err = str(exc)
                self._bans[venue].hit()
                self._alive.discard(venue)

        for sym, mids in quotes.items():
            if not mids:
                continue
            marks[sym] = Mark(
                symbol=sym,
                mid=_median(mids),
                venues=tuple(seen_at.get(sym, ())),
                ts=now,
            )

        if not ticker_ok and not marks:
            raise VenueIOError(
                "all",
                last_ticker_err or "every venue failed to fetch tickers — dead tape, not an empty book",
            )

        watch = tuple(needed)
        ohlcv_ok = False
        last_ohlcv_err: VenueIOError | None = None
        primary = self._cfg.timeframe if self._cfg.timeframe in {"1d", "1D", "1h", "4h"} else "1h"
        for i, sym in enumerate(watch):
            if pulse is not None and i % 8 == 0:
                pulse()
            try:
                if primary in {"1d", "1D"}:
                    h1 = self._ohlcv(sym, "1d", now)
                    h4 = ()
                else:
                    h1 = self._ohlcv(sym, "1h", now)
                    h4 = self._ohlcv(sym, "4h", now)
            except VenueIOError as exc:
                last_ohlcv_err = exc
                if primary in {"1d", "1D"}:
                    h1 = self._bar_cache.get((sym, "1d"), ())
                    h4 = ()
                else:
                    h1 = self._bar_cache.get((sym, "1h"), ())
                    h4 = self._bar_cache.get((sym, "4h"), ())
            bars[sym] = h1
            bars_4h[sym] = h4
            if h1 or h4:
                ohlcv_ok = True

        if not ohlcv_ok and last_ohlcv_err is not None:
            raise last_ohlcv_err

        # Daily lock stores cfg.timeframe bars in snapshot.bars. RISK_OFF still
        # needs BTC 4h SMA50 — fetch that tape only, never a 1h OHLCV.
        if primary in {"1d", "1D"} and not (bars_4h.get("BTC/USD") or bars_4h.get("BTC/USDT")):
            for btc_sym in ("BTC/USD", "BTC/USDT"):
                try:
                    got = self._ohlcv(btc_sym, "4h", now)
                except VenueIOError as exc:
                    last_ohlcv_err = exc
                    got = self._bar_cache.get((btc_sym, "4h"), ())
                if got:
                    bars_4h[btc_sym] = got
                    break

        btc_4h = bars_4h.get("BTC/USD") or bars_4h.get("BTC/USDT") or ()
        return MarketSnapshot(
            marks=marks,
            books=books,
            funding=tuple(funding),
            btc_4h_bars=btc_4h,
            bars=bars,
            bars_4h=bars_4h,
            as_of=now,
        )

    def _pull_venue(
        self,
        venue: str,
        ex: Any,
        symbols: set[str],
        now: datetime,
        quotes: dict[str, list[float]],
        seen_at: dict[str, list[str]],
        books: dict[str, Book],
        funding: list[Funding],
    ) -> None:
        try:
            with self._locks[venue]:
                tickers = ex.fetch_tickers()
        except (self._ccxt.BaseError, OSError, TimeoutError, json.JSONDecodeError) as exc:
            raise VenueIOError(venue, f"fetch_tickers: {exc}") from exc
        self._bans[venue].ok()
        # Keep what was asked for, plus the same coin on another quote (BTC/USDT
        # when BTC/USD was requested). Same answer as the old two-step test,
        # whose second step could never change the first — one comparison on the
        # base is what it always meant.
        wanted_bases = {s.split("/")[0] for s in symbols if "/" in s}
        by_sym: dict[str, list[float]] = {}
        for sym, t in tickers.items():
            base = sym.split("/")[0] if "/" in sym else ""
            if sym not in symbols and base not in wanted_bases:
                continue
            bid = _finite_pos(t.get("bid"))
            ask = _finite_pos(t.get("ask"))
            last = _finite_pos(t.get("last"))
            mids: list[float] = []
            if bid is not None and ask is not None and ask >= bid:
                mids.append((bid + ask) / 2.0)
                prev = books.get(sym)
                books[sym] = keep_listed_book(
                    prev, Book(symbol=sym, venue=venue, bid=bid, ask=ask, ts=now)
                )
            elif last is not None:
                mids.append(last)
            if mids:
                by_sym.setdefault(sym, []).extend(mids)
                if sym.split("/")[0] == "BTC":
                    if sym.endswith("/USD") or venue not in self._venue_btc:
                        self._venue_btc[venue] = mids[0]
        for sym, mids in by_sym.items():
            quotes.setdefault(sym, []).extend(mids)
            seen_at.setdefault(sym, []).append(venue)

        if hasattr(ex, "fetch_funding_rate"):
            for cand in ("BTC/USDT:USDT", "BTC/USDT", "ETH/USDT:USDT"):
                try:
                    with self._locks[venue]:
                        fr = ex.fetch_funding_rate(cand)
                except (self._ccxt.BaseError, OSError, TimeoutError, json.JSONDecodeError):
                    continue
                raw = None
                if isinstance(fr, Mapping):
                    raw = fr.get("fundingRate")
                # Funding rate may be negative; do not invent 0.0 and do not require > 0.
                if raw is None:
                    continue
                try:
                    rate_f = float(raw)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(rate_f):
                    continue
                funding.append(Funding(symbol=cand, venue=venue, rate=rate_f, ts=now))
                break

    def _ohlcv(self, symbol: str, tf: str, now: datetime) -> tuple[Bar, ...]:
        key = (symbol, tf)
        if not self._candles.should_fetch(symbol, tf, now) and key in self._bar_cache:
            return self._bar_cache[key]
        closed_open = last_closed_open(now, tf)
        limit = 260 if tf in {"1d", "1D"} else 220 if tf == "1h" else 80
        last_err: str | None = None
        saw_transport = False
        venues = list(self._ex.items())
        if tf in {"1d", "1D"}:
            venues.sort(key=lambda kv: 0 if kv[0] == "kraken" else 1)
        for venue, ex in venues:
            if self._bans[venue].blocked():
                continue
            if not hasattr(ex, "fetch_ohlcv"):
                continue
            try:
                with self._locks[venue]:
                    raw = ex.fetch_ohlcv(symbol, timeframe=tf, limit=limit)
                self._bans[venue].ok()
            except (self._ccxt.BaseError, OSError, TimeoutError, json.JSONDecodeError) as exc:
                last_err = str(exc)
                if _is_missing_symbol(exc, self._ccxt):
                    continue
                saw_transport = True
                if _soft_ban_hit(exc, self._ccxt):
                    self._bans[venue].hit()
                continue
            bars: list[Bar] = []
            for row in raw:
                try:
                    open_ms = int(row[0])
                except (TypeError, ValueError, IndexError):
                    continue
                open_time = datetime.fromtimestamp(open_ms / 1000.0, tz=timezone.utc)
                closed = open_time <= closed_open
                bar = _ccxt_bar(symbol, tf, row, closed)
                if bar is not None:
                    bars.append(bar)
            all_bars = tuple(bars)
            kept = all_bars if tf in {"1d", "1D"} else only_closed(all_bars)
            self._bar_cache[key] = kept
            self._candles.mark_fetched(symbol, tf, closed_open)
            return kept
        if key in self._bar_cache:
            return self._bar_cache[key]
        if saw_transport:
            raise VenueIOError("ohlcv", f"{symbol} {tf}: {last_err or 'every venue failed'}")
        return ()
