from datetime import datetime, timedelta, timezone

from agent1.broker.paper import PaperBroker, fill_price
from agent1.risk.engine import flatten_now
from agent1.tax import if_live_tax_usd, profile_from_cfg
from agent1.types import Book, Mark, OrderIntent, Position, Side


def _now():
    return datetime(2026, 8, 20, 12, tzinfo=timezone.utc)


def test_tax_year_nets_losses_against_gains(tmp_cfg):
    """A winner sold into a losing year owes nothing until the year is green."""
    from agent1.tax import net_tax_usd

    p = profile_from_cfg(tmp_cfg.tax)
    assert net_tax_usd(-500.0, 0.0, p) == 0.0
    assert net_tax_usd(400.0, -1000.0, p) == 0.0
    assert net_tax_usd(1000.0, -600.0, p) == net_tax_usd(400.0, 0.0, p)
    assert net_tax_usd(1000.0, 0.0, p) > net_tax_usd(400.0, 0.0, p)


def test_long_term_needs_more_than_a_year():
    """365 days to the hour is still short. The day after that is long."""
    from agent1.tax import holding_of

    day = 24 * 3600
    assert holding_of(365 * day) == "short"
    assert holding_of(366 * day) == "long"


def test_sell_with_book_uses_bid_fee_taken_basis_includes_buy_fee(tmp_cfg):
    now = _now()
    broker = PaperBroker(tmp_cfg, cash=5000)
    book = Book("ETH/USD", "kraken", bid=99.0, ask=101.0, ts=now)
    mark = Mark("ETH/USD", 100.0, ("kraken",), now)
    fee = 1.0 * 101.0 * tmp_cfg.fee_rate()
    pos = Position("ETH/USD", Side.BUY, 1.0, 101.0, now, 101.0, "sma_trend", entry_fee=fee)
    buy = broker.execute(OrderIntent("ETH/USD", Side.BUY, 1.0, "in", "sma_trend"), book, mark, now, pos)
    assert buy.price == 101.0
    assert buy.paper is True
    sell = broker.execute(OrderIntent("ETH/USD", Side.SELL, 1.0, "out", "sma_trend"), book, mark, now, None)
    assert sell.price == 99.0
    assert abs(sell.fee_usd - 1.0 * 99.0 * tmp_cfg.fee_rate()) < 1e-12
    assert sell.fee == sell.fee_usd
    assert abs(sell.cost_basis_usd - (101.0 + buy.fee)) < 1e-12
    assert sell.proceeds_usd == 99.0
    assert abs(sell.realized_pnl_usd - (99.0 - sell.fee - sell.cost_basis_usd)) < 1e-12
    assert sell.paper is True


def test_sell_without_book_uses_slip_not_stacked(tmp_cfg):
    now = _now()
    mark = Mark("ETH/USD", 100.0, ("kraken",), now)
    assert fill_price(Side.SELL, None, mark, 0.05) == 95.0
    broker = PaperBroker(tmp_cfg, cash=5000)
    pos = Position("ETH/USD", Side.BUY, 1.0, 100.0, now, 100.0, "sma_trend", entry_fee=0.26)
    broker.replace_positions((pos,))
    sell = broker.execute(OrderIntent("ETH/USD", Side.SELL, 1.0, "out", "sma_trend"), None, mark, now, None)
    expected = 100.0 * (1.0 - tmp_cfg.slip_rate())
    assert sell.price == expected
    assert abs(sell.slip_vs_mid_usd - (100.0 - expected)) < 1e-12


def test_flatten_now_omits_unmarked_and_is_conservative(tmp_cfg):
    now = _now()
    pos = Position("ETH/USD", Side.BUY, 2.0, 100.0, now, 100, "sma_trend", 0.5)
    marks = {"BTC/USD": Mark("BTC/USD", 100000.0, ("kraken",), now)}
    flat = flatten_now((pos,), marks, 1000.0, tmp_cfg.slip_rate(), tmp_cfg.fee_rate())
    assert not flat.complete
    assert flat.omitted_symbols == ("ETH/USD",)
    assert flat.equity == 1000.0
    marked = {"ETH/USD": Mark("ETH/USD", 100.0, ("kraken",), now)}
    cons = flatten_now((pos,), marked, 1000.0, tmp_cfg.slip_rate(), tmp_cfg.fee_rate())
    expect = 1000.0 + 2.0 * 100.0 * (1.0 - tmp_cfg.slip_rate()) * (1.0 - tmp_cfg.fee_rate())
    assert abs(cons.equity - expect) < 1e-9


def test_if_live_tax_zero_on_losing_sale(tmp_cfg):
    now = _now()
    broker = PaperBroker(tmp_cfg, cash=5000)
    book = Book("ETH/USD", "kraken", 90.0, 110.0, now)
    mark = Mark("ETH/USD", 100.0, ("kraken",), now)
    fee = 1.0 * 110.0 * tmp_cfg.fee_rate()
    pos = Position("ETH/USD", Side.BUY, 1.0, 110.0, now, 110.0, "sma_trend", fee)
    buy = broker.execute(OrderIntent("ETH/USD", Side.BUY, 1.0, "in", "sma_trend"), book, mark, now, pos)
    sell = broker.execute(OrderIntent("ETH/USD", Side.SELL, 1.0, "stop", "sma_trend"), book, mark, now, None)
    assert sell.realized_pnl_usd < 0
    assert sell.if_live_tax_usd == 0.0


def test_if_live_tax_positive_on_winning_short_term(tmp_cfg):
    now = _now()
    later = now + timedelta(days=10)
    broker = PaperBroker(tmp_cfg, cash=5000)
    pos = Position("ETH/USD", Side.BUY, 1.0, 100.0, now, 100.0, "sma_trend", entry_fee=0.26)
    broker.replace_positions((pos,))
    book = Book("ETH/USD", "kraken", 200.0, 201.0, later)
    mark = Mark("ETH/USD", 200.5, ("kraken",), later)
    sell = broker.execute(OrderIntent("ETH/USD", Side.SELL, 1.0, "tp", "sma_trend"), book, mark, later, None)
    assert sell.holding == "short"
    assert sell.realized_pnl_usd > 0
    profile = profile_from_cfg(tmp_cfg.tax)
    expect = if_live_tax_usd(sell.realized_pnl_usd, sell.hold_seconds, profile)
    assert expect > 0
    assert abs(sell.if_live_tax_usd - expect) < 1e-9
    rate = tmp_cfg.tax.federal_st_rate + tmp_cfg.tax.ar_st_rate
    from agent1.money import round_tax

    assert abs(sell.if_live_tax_usd - round_tax(sell.realized_pnl_usd * rate)) < 1e-9


def test_paper_flag_true_on_fills(tmp_cfg):
    now = _now()
    broker = PaperBroker(tmp_cfg, cash=5000)
    mark = Mark("ETH/USD", 100.0, ("kraken",), now)
    book = Book("ETH/USD", "kraken", 99.0, 101.0, now)
    pos = Position("ETH/USD", Side.BUY, 1.0, 101.0, now, 101.0, "sma_trend")
    buy = broker.execute(OrderIntent("ETH/USD", Side.BUY, 1.0, "in", "sma_trend"), book, mark, now, pos)
    assert buy.paper is True
