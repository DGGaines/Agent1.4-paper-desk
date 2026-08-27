"""Test venue. Immediate market fill at the mark. Never talks to Kraken."""

from __future__ import annotations

from agent1.broker.venue import SpotTicket
from agent1.types import Side


class FakeSpotVenue:
    def __init__(self, prices: dict[str, float], usd: float, fee_rate: float = 0.008) -> None:
        self.prices = dict(prices)
        self._usd = float(usd)
        self.fee_rate = fee_rate
        self._tickets: dict[str, SpotTicket] = {}
        self._n = 0
        self.unfill = False
        self.fill_qty: float | None = None
        self.hang = False
        self.aborted: list[str] = []
        self._coins: dict[str, float] = {}

    def seed_coin(self, symbol: str, qty: float) -> None:
        self._coins[symbol] = float(qty)

    def submit_market(self, symbol: str, side: Side, qty: float) -> SpotTicket:
        self._n += 1
        tid = f"fake-{self._n}"
        if self.unfill:
            t = SpotTicket(tid, symbol, side, qty, 0.0, 0.0, 0.0, True, "unfilled")
            self._tickets[tid] = t
            return t
        filled = float(self.fill_qty) if self.fill_qty is not None else qty
        filled = min(max(0.0, filled), qty)
        if side is Side.SELL and symbol in self._coins:
            have = self._coins[symbol]
            filled = min(filled, have)
        else:
            have = self._coins.get(symbol, 0.0)
        px = float(self.prices[symbol])
        fee = filled * px * self.fee_rate
        notional = filled * px
        if filled > 0:
            if side is Side.BUY:
                self._usd -= notional + fee
                self._coins[symbol] = self._coins.get(symbol, 0.0) + filled
            else:
                self._usd += notional - fee
                if symbol in self._coins:
                    self._coins[symbol] = have - filled
        t = SpotTicket(tid, symbol, side, qty, filled, px if filled > 0 else 0.0, fee, not self.hang, "open" if self.hang else "closed")
        self._tickets[tid] = t
        return t

    def poll(self, ticket_id: str) -> SpotTicket:
        return self._tickets[ticket_id]

    def abort(self, ticket_id: str) -> None:
        self.aborted.append(ticket_id)
        t = self._tickets.get(ticket_id)
        if t is None:
            return
        self._tickets[ticket_id] = SpotTicket(
            t.ticket_id, t.symbol, t.side, t.qty_requested, t.qty_filled, t.avg_price, t.fee_usd, True, "aborted"
        )

    def free_usd(self) -> float:
        return self._usd

    def free_qty(self, symbol: str) -> float:
        return float(self._coins.get(symbol, 0.0))
