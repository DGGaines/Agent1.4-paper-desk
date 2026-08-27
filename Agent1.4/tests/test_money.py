from datetime import datetime, timedelta, timezone

from agent1.broker.paper import PaperBroker
from agent1.money import floor_qty, round_tax, round_usd
from agent1.types import Book, Mark, OrderIntent, Position, Side


def test_floor_qty_never_rounds_up():
    assert floor_qty(1.000000019) == 1.00000001
    assert floor_qty(0.0) == 0.0


def test_tax_is_whole_cents():
    assert round_tax(12.344) == 12.34
    assert round_tax(12.345) == 12.35
    assert round_tax(-1) == 0.0


def test_round_trip_cash_is_reconstructable(tmp_cfg):
    """Hostile check: cash after buy+sell = start - buy fee - sell fee - spread, no dust."""
    now = datetime(2026, 8, 20, tzinfo=timezone.utc)
    later = now + timedelta(days=2)
    book = Book("ETH/USD", "kraken", bid=99.95, ask=100.05, ts=now)
    mark = Mark("ETH/USD", 100.0, ("kraken",), now)
    start = 5000.0
    broker = PaperBroker(tmp_cfg, cash=start)
    pos = Position("ETH/USD", Side.BUY, 1.0, 100.05, now, 100.05, "donchian_breakout", entry_fee=0.0)
    buy = broker.execute(OrderIntent("ETH/USD", Side.BUY, 1.0, "in", "donchian_breakout"), book, mark, now, pos)
    seated = broker.positions()[0]
    assert seated.entry_fee == buy.fee_usd
    assert seated.entry_price == buy.price
    sell_book = Book("ETH/USD", "kraken", bid=99.95, ask=100.05, ts=later)
    sell_mark = Mark("ETH/USD", 100.0, ("kraken",), later)
    sell = broker.execute(OrderIntent("ETH/USD", Side.SELL, 1.0, "out", "donchian_breakout"), sell_book, sell_mark, later, None)
    expect = round_usd(start - buy.fee_usd - sell.fee_usd - (buy.price - sell.price) * buy.qty)
    assert broker.cash() == expect
    assert broker.positions() == ()
    assert abs(sell.realized_pnl_usd - (sell.proceeds_usd - sell.fee_usd - buy.cost_basis_usd)) < 1e-9


def test_seat_uses_fill_fee_not_caller_zero(tmp_cfg):
    now = datetime(2026, 8, 20, tzinfo=timezone.utc)
    book = Book("ETH/USD", "kraken", bid=99.95, ask=100.05, ts=now)
    mark = Mark("ETH/USD", 100.0, ("kraken",), now)
    broker = PaperBroker(tmp_cfg, cash=5000)
    pos = Position("ETH/USD", Side.BUY, 1.0, 100.05, now, 100.05, "sma_trend", entry_fee=0.0)
    fill = broker.execute(OrderIntent("ETH/USD", Side.BUY, 1.0, "t", "sma_trend"), book, mark, now, pos)
    assert fill.fee_usd > 0
    assert broker.positions()[0].entry_fee == fill.fee_usd
