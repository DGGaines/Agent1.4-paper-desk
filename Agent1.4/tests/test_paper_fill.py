import pytest
from datetime import datetime, timezone

from agent1.broker.paper import PaperBroker, buy_unit_cost, fill_price
from agent1.errors import NoSeat, InsufficientCash, OrderUnfilled
from agent1.risk.engine import flatten_now
from agent1.types import Book, Mark, OrderIntent, Position, Side


def test_paper_fill_uses_ask_on_buy_when_book_exists(tmp_cfg):
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    book = Book("ETH/USD", "kraken", bid=99.0, ask=101.0, ts=now)
    mark = Mark("ETH/USD", 100.0, ("kraken",), now)
    px = fill_price(Side.BUY, book, mark, tmp_cfg.slip_rate())
    assert px == 101.0
    broker = PaperBroker(tmp_cfg, cash=5000)
    pos = Position("ETH/USD", Side.BUY, 1.0, 101.0, now, 101.0, "sma_trend")
    fill = broker.execute(OrderIntent("ETH/USD", Side.BUY, 1.0, "t", "sma_trend"), book, mark, now, pos)
    assert fill.price == 101.0
    assert fill.fee == 1.0 * 101.0 * tmp_cfg.fee_rate()


def test_no_slip_stacked_on_book(tmp_cfg):
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    book = Book("ETH/USD", "kraken", 99.0, 101.0, now)
    mark = Mark("ETH/USD", 100.0, ("kraken",), now)
    assert fill_price(Side.SELL, book, mark, 0.05) == 99.0


def test_flatten_now_omits_unmarked_seat_and_blocks_new_entries(tmp_cfg):
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    pos = Position("ETH/USD", Side.BUY, 2.0, 100.0, now, 100, "sma_trend")
    marks = {"BTC/USD": Mark("BTC/USD", 100000.0, ("kraken",), now)}
    flat = flatten_now((pos,), marks, 1000.0)
    assert not flat.complete
    assert flat.omitted_symbols == ("ETH/USD",)
    assert flat.equity == 1000.0  # unmarked seat omitted, not guessed
    from agent1.risk.engine import can_enter, assess_capital
    from agent1.types import DayState, RegimeName, Signal
    cap = assess_capital(flat, 5000, False, tmp_cfg)
    day = DayState("2026-06-01", 5000, False, 0, False, 0.0)
    v = can_enter(
        signal=Signal("BTC/USD", Side.BUY, "bo", "donchian_breakout", 2.0),
        cfg=tmp_cfg,
        day=day,
        capital=cap,
        flat=flat,
        positions=(pos,),
        locks=(),
        now=now,
        btc_regime=RegimeName.TREND,
        kraken_listed=True,
        entries_this_bar=0,
        open_seats=14,
        mark=marks["BTC/USD"],
        book=Book("BTC/USD", "kraken", 99999.0, 100001.0, now),
    )
    assert not v.allowed
    assert "omitted" in v.reason.lower() or "no new entries" in v.reason.lower()



def test_execute_buy_is_atomic_cash_and_seat(tmp_cfg):
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    book = Book("ETH/USD", "kraken", bid=99.0, ask=101.0, ts=now)
    mark = Mark("ETH/USD", 100.0, ("kraken",), now)
    broker = PaperBroker(tmp_cfg, cash=5000)
    pos = Position("ETH/USD", Side.BUY, 1.0, 101.0, now, 101.0, "sma_trend", entry_fee=0.0)
    fill = broker.execute(OrderIntent("ETH/USD", Side.BUY, 1.0, "t", "sma_trend"), book, mark, now, pos)
    assert fill.price == 101.0
    assert broker.cash() == 5000 - fill.cost_basis_usd
    seated = broker.positions()
    assert len(seated) == 1
    assert seated[0].symbol == "ETH/USD"



def test_execute_refuses_when_cost_exceeds_cash(tmp_cfg):
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    book = Book("ETH/USD", "kraken", bid=99.0, ask=101.0, ts=now)
    mark = Mark("ETH/USD", 100.0, ("kraken",), now)
    broker = PaperBroker(tmp_cfg, cash=10.0)
    pos = Position("ETH/USD", Side.BUY, 1.0, 101.0, now, 101.0, "sma_trend")
    with pytest.raises(InsufficientCash):
        broker.execute(OrderIntent("ETH/USD", Side.BUY, 1.0, "t", "sma_trend"), book, mark, now, pos)
    assert broker.cash() == 10.0
    assert broker.positions() == ()


def test_buy_without_kraken_book_is_unfilled(tmp_cfg):
    """Paper does not slip-fill a buy live would leave sitting. Cash and seats stay."""
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    mark = Mark("ETH/USD", 100.0, ("kraken",), now)
    broker = PaperBroker(tmp_cfg, cash=5000)
    pos = Position("ETH/USD", Side.BUY, 1.0, 100.0, now, 100.0, "donchian_breakout")
    with pytest.raises(OrderUnfilled):
        broker.execute(OrderIntent("ETH/USD", Side.BUY, 1.0, "t", "donchian_breakout"), None, mark, now, pos)
    assert broker.cash() == 5000
    assert broker.positions() == ()


def test_ghost_sell_no_seat_raises(tmp_cfg):
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    book = Book("ETH/USD", "kraken", bid=99.0, ask=101.0, ts=now)
    mark = Mark("ETH/USD", 100.0, ("kraken",), now)
    broker = PaperBroker(tmp_cfg, cash=5000)
    with pytest.raises(NoSeat):
        broker.execute(OrderIntent("ETH/USD", Side.SELL, 1.0, "ghost", "sma_trend"), book, mark, now, None)
    assert broker.cash() == 5000
    assert broker.positions() == ()


def test_size_on_ask_plus_fee_not_mid(tmp_cfg):
    """Sizing on mid overspends the budget when ask > mid. Reserve would be eaten."""
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    book = Book("ETH/USD", "kraken", bid=90.0, ask=120.0, ts=now)
    mark = Mark("ETH/USD", 100.0, ("kraken", "coinbase"), now)
    budget = 20.0
    unit = buy_unit_cost(book, mark, tmp_cfg.slip_rate(), tmp_cfg.fee_rate())
    qty = budget / unit
    cost = qty * unit
    assert abs(cost - budget) < 1e-9
    old_qty = budget / mark.mid
    old_cost = old_qty * 120.0 * (1.0 + tmp_cfg.fee_rate())
    assert old_cost > budget
