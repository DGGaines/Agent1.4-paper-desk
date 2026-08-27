"""Crypto jail. Unsellable names sit here after repeated scans. One miss is not a sentence."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from agent1.config import Config
from agent1.errors import JailUnreadable
from agent1.heartbeat import write_json
from agent1.market.universe import (
    REASON_NO_BID,
    REASON_NO_KRAKEN_BOOK,
    base_of,
    book_refuse_reason,
    is_dead_base,
    is_leveraged_token,
    is_sellable_spot,
)
from agent1.types import Book, MarketSnapshot

LABEL = {
    "no_bid": "NO BID",
    "no_kraken_book": "NO KRAKEN BOOK",
    "no_kraken": "NOT ON KRAKEN",
    "leveraged": "LEVERAGED",
    "not_sellable": "CAN'T SELL",
}


def jail_path(cfg: Config):
    return cfg.data_dir / "crypto_jail.json"


def _on_kraken(symbol: str, listed: frozenset[str], quotes: tuple[str, ...]) -> bool:
    if symbol in listed:
        return True
    base = base_of(symbol)
    return any(f"{base}/{q}" in listed for q in quotes)


def classify(
    symbol: str,
    book: Book | None,
    kraken_listed: frozenset[str],
    quotes: tuple[str, ...],
) -> str | None:
    """Jail reason, or None if this crypto can be sold. Fiat and USD pegs are not inmates."""
    if is_dead_base(symbol):
        return None
    if is_leveraged_token(symbol):
        return "leveraged"
    if not is_sellable_spot(symbol, quotes):
        return "not_sellable"
    if not _on_kraken(symbol, kraken_listed, quotes):
        return "no_kraken"
    refuse = book_refuse_reason(book)
    if refuse == REASON_NO_BID:
        return "no_bid"
    if refuse == REASON_NO_KRAKEN_BOOK:
        return "no_kraken_book"
    return None


def load(cfg: Config) -> dict[str, dict[str, Any]]:
    """No file means no jail yet. A file that will not parse is a fault.

    This is the list of names the desk has already decided it cannot sell out
    of. Reading it as empty would start every name at zero strikes and then
    write that empty state back over the damaged file, so the sentences would
    be gone and every inmate buyable in the same tick. Unknown is not empty.
    """
    path = jail_path(cfg)
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise JailUnreadable(str(path)) from exc
    if not isinstance(raw, dict):
        raise JailUnreadable(str(path))
    watch = raw.get("watch")
    if isinstance(watch, dict):
        raw = watch
    out: dict[str, dict[str, Any]] = {}
    for sym, row in raw.items():
        if isinstance(sym, str) and isinstance(row, dict):
            out[sym] = dict(row)
    return out


def jailed_set(state: dict[str, dict[str, Any]]) -> frozenset[str]:
    return frozenset(sym for sym, row in state.items() if row.get("jailed"))


def observe(
    cfg: Config,
    snapshot: MarketSnapshot,
    kraken_listed: frozenset[str],
    now: datetime,
) -> frozenset[str]:
    """One scan. Five unsellable hits lock a name. Five clean hits free it. Unseen inmates stay."""
    need = cfg.jail.strikes_to_jail
    free = cfg.jail.strikes_to_free
    quotes = cfg.universe.quote_fallback
    state = load(cfg)
    as_of = now.astimezone(timezone.utc).isoformat()
    for sym, bars in snapshot.bars.items():
        if not bars or is_dead_base(sym):
            continue
        reason = classify(sym, snapshot.books.get(sym), kraken_listed, quotes)
        row = state.setdefault(
            sym, {"strikes": 0, "cleans": 0, "reason": "", "jailed": False}
        )
        if reason:
            row["strikes"] = min(int(row.get("strikes") or 0) + 1, need)
            row["cleans"] = 0
            row["reason"] = reason
            if int(row["strikes"]) >= need:
                row["jailed"] = True
                row.setdefault("jailed_at", as_of)
        elif row.get("jailed"):
            row["cleans"] = int(row.get("cleans") or 0) + 1
            if int(row["cleans"]) >= free:
                row["jailed"] = False
                row["strikes"] = 0
                row["cleans"] = 0
                row["reason"] = ""
                row.pop("jailed_at", None)
        else:
            row["strikes"] = 0
            row["cleans"] = 0
            row["reason"] = ""
    try:
        write_json(jail_path(cfg), {"watch": state})
    except OSError:
        pass
    return jailed_set(state)


def view(cfg: Config) -> dict[str, Any]:
    # The panel says so when it cannot read the file. It does not say "empty",
    # and it does not take the page down with it.
    try:
        state = load(cfg)
    except JailUnreadable:
        return {
            "inmates": [],
            "n": 0,
            "strikes_to_jail": cfg.jail.strikes_to_jail,
            "unreadable": True,
            "note": "jail file unreadable — entries are stopped until it is fixed",
        }
    inmates = []
    for sym, row in sorted(state.items(), key=lambda kv: kv[0]):
        if not row.get("jailed"):
            continue
        reason = str(row.get("reason") or "not_sellable")
        inmates.append(
            {
                "symbol": sym,
                "asset": base_of(sym),
                "reason": LABEL.get(reason, "CAN'T SELL"),
                "scans": int(row.get("strikes") or 0),
            }
        )
    return {
        "inmates": inmates,
        "n": len(inmates),
        "strikes_to_jail": cfg.jail.strikes_to_jail,
        "note": (
            f"empty — {cfg.jail.strikes_to_jail} scans with no Kraken sell to lock"
            if not inmates
            else f"{len(inmates)} locked — no Kraken sell"
        ),
    }
