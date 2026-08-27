"""Kraken private spot adapter. Market tickets only. Wired when live gates open.

Does not live on LiveBroker. The broker talks SpotVenue. This is the ccxt
implementation of that surface. No withdraw/transfer helpers.
"""

from __future__ import annotations

from typing import Any

from agent1.broker.venue import SpotTicket
from agent1.errors import ConfigError, VenueIOError
from agent1.types import Side


def _num(v: Any) -> float | None:
    """None means the venue did not say. 0.0 means it said zero. Not the same."""
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


class CcxtKrakenSpot:
    def __init__(self, api_key: str, secret: str) -> None:
        if not api_key or not secret:
            raise ConfigError("Kraken live adapter needs KRAKEN_API_KEY and KRAKEN_API_SECRET")
        try:
            import ccxt
        except ImportError as exc:
            raise ConfigError("ccxt is required for a live Kraken adapter") from exc
        self._ex = ccxt.kraken(
            {
                "apiKey": api_key,
                "secret": secret,
                "enableRateLimit": True,
            }
        )

    def submit_market(self, symbol: str, side: Side, qty: float) -> SpotTicket:
        try:
            submit = getattr(self._ex, "create_order")
            raw = submit(symbol, "market", side.value, qty)
        except Exception as exc:  # noqa: BLE001 — ccxt raises many types
            raise VenueIOError("kraken", f"market {side.value} {symbol}: {exc}") from exc
        return self._ticket(raw, symbol, side, qty)

    def poll(self, ticket_id: str) -> SpotTicket:
        try:
            fetch = getattr(self._ex, "fetch_order")
            raw = fetch(ticket_id)
        except Exception as exc:  # noqa: BLE001
            raise VenueIOError("kraken", f"poll {ticket_id}: {exc}") from exc
        side = Side.BUY if str(raw.get("side") or "buy").lower() == "buy" else Side.SELL
        return self._ticket(raw, str(raw.get("symbol") or ""), side, float(raw.get("amount") or 0))

    def abort(self, ticket_id: str) -> None:
        try:
            fn = getattr(self._ex, "cancel_order")
            fn(ticket_id)
        except Exception as exc:  # noqa: BLE001
            raise VenueIOError("kraken", f"abort {ticket_id}: {exc}") from exc

    def free_usd(self) -> float:
        try:
            bal = self._ex.fetch_balance()
        except Exception as exc:  # noqa: BLE001
            raise VenueIOError("kraken", f"balance: {exc}") from exc
        free = (bal.get("free") or {}) if isinstance(bal, dict) else {}
        for key in ("USD", "ZUSD", "USDT"):
            if key in free:
                try:
                    return float(free[key] or 0.0)
                except (TypeError, ValueError):
                    continue
        return 0.0

    def free_qty(self, symbol: str) -> float:
        """Coins the venue says are unencumbered. The book does not get a vote.

        Kraken still answers in legacy names for the majors (XXBT, ZUSD), and
        ccxt does not always normalise them, so the aliases are checked too.
        """
        try:
            bal = self._ex.fetch_balance()
        except Exception as exc:  # noqa: BLE001
            raise VenueIOError("kraken", f"balance {symbol}: {exc}") from exc
        free = (bal.get("free") or {}) if isinstance(bal, dict) else {}
        base = symbol.split("/")[0].split(":")[0].upper()
        names = [base, f"X{base}", f"Z{base}"]
        if base == "BTC":
            names += ["XBT", "XXBT"]
        for key in names:
            if key in free:
                try:
                    return float(free[key] or 0.0)
                except (TypeError, ValueError):
                    continue
        return 0.0

    def _ticket(self, raw: Any, symbol: str, side: Side, qty_req: float) -> SpotTicket:
        if not isinstance(raw, dict):
            raise VenueIOError("kraken", "ticket was not a mapping")
        # Filled means filled. The old fallback to "amount" read the size we
        # *asked* for, so an open or rejected ticket came back looking fully
        # done and the book seated coins the venue never bought. A missing
        # field is reconstructed from what is left, never from the request.
        filled = _num(raw.get("filled"))
        if filled is None:
            amount = _num(raw.get("amount"))
            remaining = _num(raw.get("remaining"))
            filled = max(0.0, amount - remaining) if (amount is not None and remaining is not None) else 0.0
        avg = raw.get("average") or raw.get("price") or 0.0
        try:
            avg_f = float(avg or 0.0)
        except (TypeError, ValueError):
            avg_f = 0.0
        fee_usd = 0.0
        fee = raw.get("fee") or {}
        if isinstance(fee, dict) and fee.get("cost") is not None:
            try:
                fee_usd = float(fee["cost"])
            except (TypeError, ValueError):
                fee_usd = 0.0
        status = str(raw.get("status") or "")
        closed = status.lower() in {"closed", "canceled", "cancelled", "expired"} or bool(raw.get("remaining") == 0)
        return SpotTicket(
            ticket_id=str(raw.get("id") or ""),
            symbol=symbol,
            side=side,
            qty_requested=qty_req,
            qty_filled=filled,
            avg_price=avg_f,
            fee_usd=fee_usd,
            closed=closed,
            status=status or "unknown",
        )
