"""Tradability filters. No Kraken sell path means no buy. Unlisted names may still be watched for jail."""

from __future__ import annotations

import re
from typing import Iterable

from agent1.types import Book

# 3L / 3S are always leveraged. UP / DOWN / BULL / BEAR only count as leveraged
# when something that looks like a real ticker is left after removing them:
# BTCUP is a leveraged BTC token, JUP is Jupiter and trades on Kraken as itself.
# The old pattern dropped JUP from the universe entirely and never said why.
_LEVERAGED_NUM = re.compile(r"\d[LS]$", re.IGNORECASE)
_LEVERAGED_WORD = re.compile(r"(UP|DOWN|BULL|BEAR)$", re.IGNORECASE)
_MIN_STEM = 2
_QUOTES = ("USD", "USDT", "USDC")

# Fiat FX bases. These are not crypto we can sell on Kraken. USD is a quote, not a base here.
_FIAT_BASES = frozenset(
    {
        "EUR",
        "GBP",
        "AUD",
        "CAD",
        "JPY",
        "CHF",
        "NZD",
        "SGD",
        "HKD",
        "KRW",
        "TRY",
        "ZAR",
        "MXN",
        "BRL",
        "INR",
        "CNY",
        "SEK",
        "NOK",
        "DKK",
        "PLN",
        "TWD",
        "THB",
        "IDR",
        "PHP",
        "ILS",
        "AED",
        "SAR",
        "CZK",
        "HUF",
        "RON",
        "BGN",
        "CLP",
        "COP",
        "ARS",
        "PEN",
        "UAH",
        "RUB",
        "MYR",
        "VND",
        "PKR",
        "EGP",
        "QAR",
        "KWD",
        "BHD",
    }
)

# USD pegs. A peg cannot clear taker fees. Quote stables (BTC/USDT) stay valid.
# PAXG is gold — it moves — and is not in this set.
_STABLE_BASES = frozenset(
    {
        "USDT",
        "USDC",
        "DAI",
        "TUSD",
        "FDUSD",
        "USDP",
        "GUSD",
        "PYUSD",
        "USDS",
        "BUSD",
        "FRAX",
        "LUSD",
        "USDE",
        "USD1",
        "RLUSD",
    }
)

REASON_NOT_ON_KRAKEN = "Kraken does not list this pair — no entry (live rehearsal)"
REASON_NOT_SELLABLE = "not sellable spot — cannot sell, refuse."
REASON_NO_BID = "No bid — cannot sell, refuse."
REASON_NO_KRAKEN_BOOK = "no Kraken book — cannot sell, refuse."


def base_of(symbol: str) -> str:
    return symbol.split("/")[0].split(":")[0]


def quote_of(symbol: str) -> str:
    rest = symbol.split("/", 1)
    if len(rest) < 2:
        return ""
    return rest[1].split(":")[0]


def is_leveraged_token(symbol: str) -> bool:
    base = base_of(symbol)
    if _LEVERAGED_NUM.search(base):
        return True
    m = _LEVERAGED_WORD.search(base)
    if m is None:
        return False
    return len(base) - len(m.group(0)) >= _MIN_STEM


def is_fiat_base(symbol: str) -> bool:
    """True for fiat FX bases (EUR, GBP, AUD, …). Not a crypto we can sell."""
    return base_of(symbol).upper() in _FIAT_BASES


def is_stable_base(symbol: str) -> bool:
    """True for USD peg bases (USDT, USDC, …). A peg cannot clear taker fees."""
    return base_of(symbol).upper() in _STABLE_BASES


def is_dead_base(symbol: str) -> bool:
    """Fiat FX or USD peg. Not a crypto we can profit from on spot."""
    return is_fiat_base(symbol) or is_stable_base(symbol)


def quote_allowed(symbol: str, quotes: Iterable[str]) -> bool:
    return quote_of(symbol) in set(quotes)


def is_sellable_spot(symbol: str, quotes: Iterable[str] | None = None) -> bool:
    """Allowed quote, not leveraged, not a fiat FX or USD-peg base. Listing and book are separate gates."""
    allowed = tuple(quotes) if quotes is not None else _QUOTES
    return quote_allowed(symbol, allowed) and not is_leveraged_token(symbol) and not is_dead_base(symbol)


def usable_kraken_bid(book: Book | None) -> bool:
    """A live Kraken bid we could actually sell into. Coinbase-only tape is not that."""
    return book_refuse_reason(book) is None


def book_refuse_reason(book: Book | None) -> str | None:
    """Named refuse if there is no fillable Kraken bid. None means the book is sellable."""
    if book is None or book.bid <= 0 or book.ask < book.bid:
        return REASON_NO_BID
    if book.venue.lower() != "kraken":
        return REASON_NO_KRAKEN_BOOK
    return None


def pick_quote(base: str, available: Iterable[str], quotes: tuple[str, ...]) -> str | None:
    have = set(available)
    for q in quotes:
        cand = f"{base}/{q}"
        if cand in have:
            return cand
    return None


def _kraken_lists_base(symbol: str, kraken_listed: frozenset[str], quotes: tuple[str, ...]) -> bool:
    if symbol in kraken_listed:
        return True
    # Same-base other allowed quote still ok (BTC/USDT when Kraken prints BTC/USD).
    base = base_of(symbol)
    return any(f"{base}/{q}" in kraken_listed for q in quotes)


def filter_universe(
    symbols: Iterable[str],
    *,
    quotes: tuple[str, ...],
    no_leveraged: bool,
    kraken_listed: frozenset[str] | None,
    require_kraken: bool,
) -> tuple[str, ...]:
    """Drop fiat FX, USD pegs, leveraged tokens, and (when required) names Kraken does not list.

    Does not invent prices or pass FX or pegs. Age / bar count is not a gate *here* — a
    brand-new Kraken listing with a live bid is watched, marked, and jailable from day one.

    It is still not buyable on day one, and that is a different rule in a different file:
    the entry needs a close above SMA200, so a name has to print 200 closed bars before
    `donchian_breakout` will ever say buy. Watching is not a promise to trade.
    """
    out: list[str] = []
    seen: set[str] = set()
    for sym in symbols:
        if not quote_allowed(sym, quotes):
            continue
        if is_dead_base(sym):
            continue
        if no_leveraged and is_leveraged_token(sym):
            continue
        if require_kraken and kraken_listed is not None and not _kraken_lists_base(sym, kraken_listed, quotes):
            continue
        if sym in seen:
            continue
        seen.add(sym)
        out.append(sym)
    return tuple(out)
