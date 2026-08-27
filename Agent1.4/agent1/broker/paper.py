"""Immediate paper fills. Cross the spread when a book exists; do not stack slip on top."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Mapping
from uuid import uuid4

from agent1.config import Config
from agent1.errors import InsufficientCash, NoSeat, OrderUnfilled
from agent1.market.universe import book_refuse_reason
from agent1.money import floor_qty, round_usd
from agent1.risk.engine import flatten_now as flatten_now_equity
from agent1.tax import TaxProfile, holding_of, if_live_tax_usd, profile_from_cfg
from agent1.types import Book, Fill, FlattenNowEquity, Mark, OrderIntent, Position, Side


def fill_price(side: Side, book: Book | None, mark: Mark, slip_rate: float) -> float:
    """Buy the ask / sell the bid when the book is real. Else mark ± slip. Never both."""
    if book is not None and book.bid > 0 and book.ask > 0 and book.ask >= book.bid:
        return book.ask if side == Side.BUY else book.bid
    if side == Side.BUY:
        return mark.mid * (1.0 + slip_rate)
    return mark.mid * (1.0 - slip_rate)


def buy_unit_cost(book: Book | None, mark: Mark, slip_rate: float, fee_rate: float) -> float:
    """Cash spent to buy 1 qty: worst-case fill × (1+fee). Size against this, never mid."""
    return fill_price(Side.BUY, book, mark, slip_rate) * (1.0 + fee_rate)


class PaperBroker:
    def __init__(
        self,
        cfg: Config,
        cash: float | None = None,
        tax_profile: TaxProfile | None = None,
    ) -> None:
        self._cfg = cfg
        self._cash = cfg.account.starting_equity if cash is None else cash
        self._cash = round_usd(self._cash)
        self._positions: dict[str, Position] = {}
        self._tax = tax_profile if tax_profile is not None else profile_from_cfg(cfg.tax)

    def cash(self) -> float:
        return self._cash

    def positions(self) -> tuple[Position, ...]:
        return tuple(self._positions.values())

    def replace_positions(self, positions: tuple[Position, ...]) -> None:
        self._positions = {p.symbol: p for p in positions}

    def set_cash(self, cash: float) -> None:
        self._cash = round_usd(cash)

    def match_book(self, symbol: str | None = None) -> None:
        """Paper is the book. There is no venue to follow."""
        return

    def flatten_now(
        self,
        marks: Mapping[str, Mark],
        books: Mapping[str, Book] | None = None,
    ) -> FlattenNowEquity:
        return flatten_now_equity(
            self.positions(),
            marks,
            self._cash,
            self._cfg.slip_rate(),
            self._cfg.fee_rate(),
            books=books,
        )

    def _quote_fill(self, intent: OrderIntent, book: Book | None, mark: Mark, now: datetime) -> Fill:
        qty = floor_qty(intent.qty)
        if qty <= 0:
            qty = 0.0
        price = fill_price(intent.side, book, mark, self._cfg.slip_rate())
        price = round_usd(price)
        notional = round_usd(qty * price)
        fee = round_usd(notional * self._cfg.fee_rate())
        if intent.side == Side.BUY:
            slip_vs_mid = max(0.0, round_usd((price - mark.mid) * qty))
        else:
            slip_vs_mid = max(0.0, round_usd((mark.mid - price) * qty))
        seated = self._positions.get(intent.symbol)
        if intent.side == Side.BUY:
            return Fill(
                symbol=intent.symbol,
                side=intent.side,
                qty=qty,
                price=price,
                fee=fee,
                ts=now,
                reason=intent.reason,
                order_id=uuid4().hex[:12],
                proceeds_usd=0.0,
                cost_basis_usd=round_usd(notional + fee),
                fee_usd=fee,
                slip_vs_mid_usd=slip_vs_mid,
                realized_pnl_usd=0.0,
                if_live_tax_usd=0.0,
                hold_seconds=0.0,
                holding="short",
                paper=True,
            )
        if seated is None:
            entry_price = 0.0
            entry_fee = 0.0
            hold_s = 0.0
        else:
            qty = seated.qty
            notional = round_usd(qty * price)
            fee = round_usd(notional * self._cfg.fee_rate())
            slip_vs_mid = max(0.0, round_usd((mark.mid - price) * qty))
            entry_price = seated.entry_price
            entry_fee = seated.entry_fee
            hold_s = (now - seated.entry_time).total_seconds()
        peak = seated.high_water if seated is not None and seated.high_water > 0 else entry_price
        trough = (
            seated.low_water
            if seated is not None and seated.low_water > 0
            else entry_price
        )
        mfe_pct = ((peak - entry_price) / entry_price) if entry_price else 0.0
        mae_pct = ((entry_price - trough) / entry_price) if entry_price else 0.0
        mfe_usd = round_usd(max(0.0, (peak - entry_price) * qty))
        mae_usd = round_usd(max(0.0, (entry_price - trough) * qty))
        cost_basis = round_usd(qty * entry_price + entry_fee)
        realized = round_usd(notional - fee - cost_basis)
        holding = holding_of(hold_s)
        tax = if_live_tax_usd(realized, hold_s, self._tax)
        return Fill(
            symbol=intent.symbol,
            side=intent.side,
            qty=qty,
            price=price,
            fee=fee,
            ts=now,
            reason=intent.reason,
            order_id=uuid4().hex[:12],
            proceeds_usd=notional,
            cost_basis_usd=cost_basis,
            fee_usd=fee,
            slip_vs_mid_usd=slip_vs_mid,
            realized_pnl_usd=realized,
            if_live_tax_usd=tax,
            hold_seconds=hold_s,
            holding=holding,
            paper=True,
            mae_usd=mae_usd,
            mfe_usd=mfe_usd,
            mae_pct=mae_pct,
            mfe_pct=mfe_pct,
            entry_fee_usd=entry_fee,
        )

    def execute(
        self,
        intent: OrderIntent,
        book: Book | None,
        mark: Mark,
        now: datetime,
        position_after: Position | None,
    ) -> Fill:
        """Price, move cash, and seat/unseat in one function.

        BUY with no fillable Kraken book raises OrderUnfilled — cash and seats stay.
        BUY with a book sizes and debits against ask + fee.
        If notional + fee > cash, raise InsufficientCash. Cash never goes negative.
        SELL of a symbol with no seat raises NoSeat. Never invents free money.
        A crash is either before the trade or after a complete cash+seat commit.
        """
        if intent.side == Side.SELL and intent.symbol not in self._positions:
            raise NoSeat(intent.symbol)
        if intent.side == Side.BUY:
            if intent.symbol in self._positions:
                # This used to overwrite the seat: the cash for both buys was
                # gone and only the second lot's qty survived. can_enter refuses
                # add-ons, so reaching here means something upstream is broken
                # and the book must stop, not quietly eat a position.
                raise OrderUnfilled(
                    intent.symbol,
                    intent.side.value,
                    "already seated — a second buy would erase the first lot",
                )
            why = book_refuse_reason(book)
            if why:
                raise OrderUnfilled(intent.symbol, intent.side.value, why)

        fill = self._quote_fill(intent, book, mark, now)

        if intent.side == Side.BUY:
            need = fill.cost_basis_usd
            if need > self._cash + 1e-12:
                raise InsufficientCash(need, self._cash)
            self._cash = round_usd(self._cash - need)
            if self._cash < -1e-12:
                self._cash = round_usd(self._cash + need)
                raise InsufficientCash(need, self._cash)
            strategy = position_after.strategy if position_after is not None else intent.strategy
            self._positions[fill.symbol] = Position(
                symbol=fill.symbol,
                side=Side.BUY,
                qty=fill.qty,
                entry_price=fill.price,
                entry_time=now,
                high_water=fill.price,
                strategy=strategy,
                entry_fee=fill.fee_usd,
                low_water=fill.price,
            )
        else:
            self._cash = round_usd(self._cash + fill.proceeds_usd - fill.fee_usd)
            del self._positions[fill.symbol]
        return fill

    def mark_excursions(self, marks: Mapping[str, Mark], bars: Mapping[str, tuple] | None = None) -> None:
        """Update high/low water from the closed bar, else the mark. Does not trade."""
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

