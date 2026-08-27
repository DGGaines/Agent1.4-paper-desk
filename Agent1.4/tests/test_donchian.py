"""Daily Donchian 20/10 + SMA200. The engine, not a parked squeeze toy."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from agent1.strategy.donchian_breakout import propose, should_exit_signal, should_flatten_sma200
from agent1.strategy.engine import evaluate
from agent1.types import Action, Regime, RegimeName, Side
from tests.conftest import make_bars, rising


def _reg(name=RegimeName.TREND) -> Regime:
    return Regime(name, "test", 22.0, False, 0.01, False, False, "")


def _breakout_above_sma200():
    # SMA200 ~ 100; last close 110 clears a 20-bar high of ~100.2
    return [100.0] * 209 + [110.0]


def _breakout_under_sma200():
    # Prior 20-bar high ~50.1; last 55 breaks it; SMA200 stays near 185
    return [200.0] * 180 + [50.0] * 29 + [55.0]


def test_donchian_does_not_fire_without_breakout(tmp_cfg):
    now = datetime(2026, 6, 20, tzinfo=timezone.utc)
    bars = make_bars([100.0] * 219 + [100.1], symbol="ETH/USD", tf="1d")
    result = propose("ETH/USD", bars, (), _reg(RegimeName.SQUEEZE), tmp_cfg, now)
    assert result.signal.side is None
    blob = result.signal.reason.lower()
    assert "breakout" in blob or "cleared" in blob


def test_donchian_buys_on_20_bar_break_above_sma200(tmp_cfg):
    now = datetime(2026, 6, 20, tzinfo=timezone.utc)
    bars = make_bars(_breakout_above_sma200(), symbol="ETH/USD", tf="1d")
    result = propose("ETH/USD", bars, (), _reg(RegimeName.RANGE), tmp_cfg, now)
    assert result.signal.side is Side.BUY
    assert result.decision.action == Action.BUY
    assert "sma" in result.signal.reason.lower()


def test_donchian_skips_breakout_under_sma200(tmp_cfg):
    now = datetime(2026, 6, 20, tzinfo=timezone.utc)
    bars = make_bars(_breakout_under_sma200(), symbol="ETH/USD", tf="1d")
    result = propose("ETH/USD", bars, (), _reg(), tmp_cfg, now)
    assert result.signal.side is None
    assert "sma" in result.signal.reason.lower()


def test_not_enough_bars_for_sma200_is_skip_not_buy(tmp_cfg):
    now = datetime(2026, 6, 20, tzinfo=timezone.utc)
    # 22 bars: enough for a 20-bar channel, not for SMA200
    prior = [100.0] * 21
    bars = make_bars(prior + [max(prior[-20:]) + 5.0], symbol="ETH/USD", tf="1d")
    result = propose("ETH/USD", bars, (), _reg(), tmp_cfg, now)
    assert result.signal.side is None
    assert "sma" in result.signal.reason.lower()


def test_evaluate_calls_donchian_without_squeeze(tmp_cfg):
    now = datetime(2026, 6, 20, tzinfo=timezone.utc)
    btc_4h = make_bars(rising(60, 100, 0.2), symbol="BTC/USD", tf="4h")
    btc_1h = make_bars(rising(30, 100, 0.05), symbol="BTC/USD")
    alt = make_bars(_breakout_above_sma200(), symbol="ETH/USD", tf="1d")
    result = evaluate("ETH/USD", alt, (), btc_4h, btc_1h, (), tmp_cfg, now)
    assert result.regime.name != RegimeName.RISK_OFF
    assert result.signal.strategy == "donchian_breakout"
    assert result.signal.side is Side.BUY


def test_evaluate_does_not_propose_trend_sma_or_mean_reversion(tmp_cfg):
    now = datetime(2026, 6, 20, tzinfo=timezone.utc)
    btc_4h = make_bars(rising(60, 100, 0.2), symbol="BTC/USD", tf="4h")
    btc_1h = make_bars(rising(30, 100, 0.05), symbol="BTC/USD")
    alt = make_bars(_breakout_above_sma200(), symbol="ETH/USD", tf="1d")
    result = evaluate("ETH/USD", alt, (), btc_4h, btc_1h, (), tmp_cfg, now)
    assert result.signal.strategy != "sma_trend"
    assert result.signal.strategy != "mean_reversion"


def test_ten_bar_low_is_the_donchian_exit(tmp_cfg):
    bars = make_bars([100.0] * 15 + [80.0], symbol="ETH/USD", tf="1d")
    assert should_exit_signal(bars, tmp_cfg) is True
    hold = make_bars([100.0] * 16, symbol="ETH/USD", tf="1d")
    assert should_exit_signal(hold, tmp_cfg) is False


def test_sma200_flatten_when_close_under(tmp_cfg):
    under = make_bars([200.0] * 209 + [50.0], symbol="ETH/USD", tf="1d")
    assert should_flatten_sma200(under, tmp_cfg) is True
    above = make_bars(_breakout_above_sma200(), symbol="ETH/USD", tf="1d")
    assert should_flatten_sma200(above, tmp_cfg) is False
    short = make_bars([100.0] * 30, symbol="ETH/USD", tf="1d")
    assert should_flatten_sma200(short, tmp_cfg) is False


def test_forming_daily_bar_does_not_exit(tmp_cfg):
    """A dump on the unclosed daily candle is tape, not a Donchian/SMA200 exit."""
    from agent1.risk.engine import check_exit
    from agent1.types import Book, Mark, Position, Side

    now = datetime(2026, 6, 20, tzinfo=timezone.utc)
    hold = make_bars([100.0] * 16, symbol="ETH/USD", tf="1d")
    dump = replace(
        hold[-1],
        close=50.0,
        low=50.0,
        closed=False,
        open_time=hold[-1].close_time,
        close_time=hold[-1].close_time + timedelta(days=1),
    )
    mixed = hold + (dump,)
    assert should_exit_signal(hold, tmp_cfg) is False
    assert should_exit_signal(mixed, tmp_cfg) is False
    above = make_bars(_breakout_above_sma200(), symbol="ETH/USD", tf="1d")
    forming_under = replace(above[-1], close=50.0, low=50.0, closed=False)
    assert should_flatten_sma200(above[:-1] + (forming_under,), tmp_cfg) is False
    pos = Position("ETH/USD", Side.BUY, 1.0, 100.0, now, 100.0, "donchian_breakout")
    mark = Mark("ETH/USD", 50.0, ("kraken",), now)
    book = Book("ETH/USD", "kraken", 49.0, 51.0, now)
    reason = check_exit(pos, mark, now, mixed, tmp_cfg, book)
    assert not reason.should_exit
