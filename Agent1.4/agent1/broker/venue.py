"""Spot venue surface for live. No withdraw, no transfer, no create_order name."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from agent1.types import Side


@dataclass(frozen=True)
class SpotTicket:
    ticket_id: str
    symbol: str
    side: Side
    qty_requested: float
    qty_filled: float
    avg_price: float
    fee_usd: float
    closed: bool
    status: str


class SpotVenue(Protocol):
    def submit_market(self, symbol: str, side: Side, qty: float) -> SpotTicket: ...
    def poll(self, ticket_id: str) -> SpotTicket: ...
    def abort(self, ticket_id: str) -> None: ...
    def free_usd(self) -> float: ...
    def free_qty(self, symbol: str) -> float: ...
