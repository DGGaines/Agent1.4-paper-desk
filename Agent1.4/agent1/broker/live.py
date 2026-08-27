"""Live broker. Same execute() as paper. Stays locked until every gate is open.

Unarmed LiveBroker (no cfg, or gates closed) refuses every mutating call.
Armed LiveBroker submits a Kraken *market* ticket through SpotVenue, polls,
then seats from the *venue* fill — not the paper price guess. No withdraw,
no transfer, no create_order method on this class.
"""

from __future__ import annotations

from dataclasses import replace
import time
from datetime import datetime
from typing import Mapping

from agent1.broker.venue import SpotTicket, SpotVenue
from agent1.config import Config
from agent1.errors import InsufficientCash, LiveTradingDisabled, NoSeat, OrderUnfilled, VenueIOError
from agent1.money import floor_qty, round_usd
from agent1.risk.engine import flatten_now as flatten_now_equity
from agent1.tax import TaxProfile, holding_of, if_live_tax_usd, profile_from_cfg
from agent1.types import Book, Fill, FlattenNowEquity, Mark, OrderIntent, Position, Side

_POLL_S = 0.25
_POLL_MAX_S = 20.0
_CASH_CUSHION = 0.01


def _locked(what: str) -> LiveTradingDisabled:
    return LiveTradingDisabled(f"live path locked — {what}. Paper only until every gate is open.")


class LiveBroker:
    """Protocol twin of PaperBroker. Default constructor is a locked door."""

    def __init__(
        self,
        cfg: Config | None = None,
        *,
        venue: SpotVenue | None = None,
        cash: float | None = None,
        tax_profile: TaxProfile | None = None,
    ) -> None:
        self._cfg = cfg
        self._venue = venue
        armed = bool(cfg is not None and venue is not None and cfg.live_gates_open())
        self._armed = armed
        self._cash = 0.0
        self._positions: dict[str, Position] = {}
        self._tax = tax_profile
        if armed and cfg is not None:
            self._cash = cfg.account.starting_equity if cash is None else cash
            self._tax = tax_profile if tax_profile is not None else profile_from_cfg(cfg.tax)

    def cash(self) -> float:
        if not self._armed:
            raise _locked("cash()")
        return self._cash

    def positions(self) -> tuple[Position, ...]:
        if not self._armed:
            raise _locked("positions()")
        return tuple(self._positions.values())

    def set_cash(self, cash: float) -> None:
        if not self._armed:
            raise _locked("set_cash()")
        self._cash = cash

    def replace_positions(self, positions: tuple[Position, ...]) -> None:
        if not self._armed:
            raise _locked("replace_positions()")
        self._positions = {p.symbol: p for p in positions}

    def match_book(self, symbol: str | None = None) -> None:
        """Keep seated qty from inventing coins the venue does not hold.

        execute() already applied the ticket. This only shrinks a seat when the
        venue reports a smaller free qty. It does not wipe a seat just because
        a test venue never tracked that coin, and it does not copy USD (the
        venue wallet and the instance cash can start at different numbers).
        """
        if not self._armed:
            raise _locked("match_book()")
        if self._venue is None:
            return
        names = (symbol,) if symbol else tuple(self._positions)
        for sym in names:
            if not sym:
                continue
            pos = self._positions.get(sym)
            if pos is None:
                continue
            try:
                have = float(self._venue.free_qty(sym))
            except (
                VenueIOError,
                OSError,
                RuntimeError,
                KeyError,
                ValueError,
                TypeError,
                AttributeError,
            ):
                # Unknown is not zero. A wallet call that failed must never be
                # read as "the venue holds nothing" — that would wipe the seat.
                continue
            if have < 0:
                have = 0.0
            if have <= 1e-12:
                continue
            if have + 1e-12 >= pos.qty:
                continue
            self._positions[sym] = replace(pos, qty=have)

    def mark_excursions(self, marks: Mapping[str, Mark], bars: Mapping[str, tuple] | None = None) -> None:
        if not self._armed:
            raise _locked("mark_excursions()")
        for sym, pos in list(self._positions.items()):
            hi = pos.high_water if pos.high_water > 0 else pos.entry_price
            lo = pos.low_water if pos.low_water > 0 else pos.entry_price
            seq = ()
            if bars is not None:
                seq = tuple(b for b in (bars.get(sym) or ()) if getattr(b, "closed", True))
            if seq:
                hi = max(hi, seq[-1].high)
                lo = min(lo, seq[-1].low)
            else:
                mark = marks.get(sym)
                if mark is not None and mark.mid > 0:
                    hi = max(hi, mark.mid)
                    lo = min(lo, mark.mid)
            self._positions[sym] = replace(pos, high_water=hi, low_water=lo)

    def flatten_now(
        self,
        marks: Mapping[str, Mark],
        books: Mapping[str, Book] | None = None,
    ) -> FlattenNowEquity:
        if not self._armed or self._cfg is None:
            raise _locked("flatten_now()")
        return flatten_now_equity(
            self.positions(),
            marks,
            self._cash,
            self._cfg.slip_rate(),
            self._cfg.fee_rate(),
            books=books,
        )

    def execute(
        self,
        intent: OrderIntent,
        book: Book | None,
        mark: Mark,
        now: datetime,
        position_after: Position | None,
    ) -> Fill:
        if not self._armed or self._cfg is None or self._venue is None or self._tax is None:
            raise _locked(f"execute {intent.side.value} {intent.symbol}")
        if intent.side is Side.SELL and intent.symbol not in self._positions:
            raise NoSeat(intent.symbol)
        if intent.side is Side.BUY:
            from agent1.broker.paper import buy_unit_cost

            need = round_usd(intent.qty * buy_unit_cost(book, mark, self._cfg.slip_rate(), self._cfg.fee_rate()))
            # A market ticket prices after we submit. Check against a cushion so
            # a fill that comes in worse than the quote cannot drive real cash
            # negative — there is no undo on a venue.
            if round_usd(need * (1.0 + _CASH_CUSHION)) > self._cash + 1e-12:
                raise InsufficientCash(need, self._cash)

        ticket = self._venue.submit_market(intent.symbol, intent.side, intent.qty)
        ticket = self._wait_closed(ticket)
        if ticket.qty_filled <= 0 or ticket.avg_price <= 0:
            self._try_abort(ticket.ticket_id)
            ticket = self._poll_once(ticket)
            if ticket.qty_filled <= 0 or ticket.avg_price <= 0:
                raise OrderUnfilled(intent.symbol, intent.side.value, ticket.status or "zero fill")

        qty = floor_qty(ticket.qty_filled)
        if qty <= 0:
            raise OrderUnfilled(intent.symbol, intent.side.value, ticket.status or "zero fill")
        price = round_usd(ticket.avg_price)
        fee = round_usd(ticket.fee_usd if ticket.fee_usd > 0 else qty * price * self._cfg.fee_rate())
        notional = round_usd(qty * price)
        if intent.side is Side.BUY:
            # Venue already filled. Seat what it filled. Do not raise cash here.
            slip = max(0.0, (price - mark.mid) * qty)
            fill = Fill(
                symbol=intent.symbol,
                side=intent.side,
                qty=qty,
                price=price,
                fee=fee,
                ts=now,
                reason=intent.reason,
                order_id=ticket.ticket_id,
                proceeds_usd=0.0,
                cost_basis_usd=round_usd(notional + fee),
                fee_usd=fee,
                slip_vs_mid_usd=slip,
                realized_pnl_usd=0.0,
                if_live_tax_usd=0.0,
                hold_seconds=0.0,
                holding="short",
                paper=False,
            )
            self._cash = round_usd(self._cash - fill.cost_basis_usd)
            seated = Position(
                symbol=intent.symbol,
                side=Side.BUY,
                qty=qty,
                entry_price=price,
                entry_time=now,
                high_water=price,
                strategy=intent.strategy if position_after is None else position_after.strategy,
                entry_fee=fee,
                low_water=price,
            )
            self._positions[intent.symbol] = seated
            self.match_book(intent.symbol)
            return fill

        seated = self._positions[intent.symbol]
        sold = min(qty, seated.qty)
        frac = sold / seated.qty if seated.qty > 0 else 1.0
        notional = round_usd(sold * price)
        fee = round_usd(ticket.fee_usd if ticket.fee_usd > 0 else notional * self._cfg.fee_rate())
        fee_basis = round_usd(seated.entry_fee * frac)
        cost_basis = round_usd(sold * seated.entry_price + fee_basis)
        realized = round_usd(notional - fee - cost_basis)
        hold_s = (now - seated.entry_time).total_seconds()
        tax = if_live_tax_usd(realized, hold_s, self._tax)
        slip = max(0.0, round_usd((mark.mid - price) * sold))
        fill = Fill(
            symbol=intent.symbol,
            side=intent.side,
            qty=sold,
            price=price,
            fee=fee,
            ts=now,
            reason=intent.reason,
            order_id=ticket.ticket_id,
            proceeds_usd=notional,
            cost_basis_usd=cost_basis,
            fee_usd=fee,
            slip_vs_mid_usd=slip,
            realized_pnl_usd=realized,
            if_live_tax_usd=tax,
            hold_seconds=hold_s,
            holding=holding_of(hold_s),
            paper=False,
        )
        self._cash = round_usd(self._cash + fill.proceeds_usd - fill.fee_usd)
        leftover = seated.qty - sold
        if leftover > 1e-12:
            self._positions[intent.symbol] = replace(
                seated,
                qty=leftover,
                entry_fee=round_usd(seated.entry_fee - fee_basis),
            )
        else:
            del self._positions[intent.symbol]
        self.match_book(intent.symbol)
        return fill

    def _try_abort(self, ticket_id: str) -> None:
        try:
            self._venue.abort(ticket_id)
        except (OSError, RuntimeError, KeyError, ValueError):
            pass

    def _poll_once(self, ticket: SpotTicket) -> SpotTicket:
        try:
            return self._venue.poll(ticket.ticket_id)
        except (OSError, RuntimeError, KeyError, ValueError):
            return ticket

    def _wait_closed(self, ticket: SpotTicket) -> SpotTicket:
        if ticket.closed:
            return ticket
        deadline = time.monotonic() + _POLL_MAX_S
        while time.monotonic() < deadline:
            time.sleep(_POLL_S)
            ticket = self._venue.poll(ticket.ticket_id)
            if ticket.closed:
                return ticket
        self._try_abort(ticket.ticket_id)
        return self._poll_once(ticket)
