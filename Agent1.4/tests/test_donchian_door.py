"""Donchian-door check. A short sine is not a 20/10 + SMA200 buy.

Not a TREND SMA suite. The refuse stays a refuse.
"""

from datetime import datetime, timezone

from agent1.strategy.engine import evaluate
from agent1.types import Action
from tests.conftest import make_bars, rising, sine_range


def test_engine_buy_door_is_donchian_not_sma(tmp_cfg):
    # evaluate() is Donchian now. A short sine is not a 20/10 + SMA200 buy.
    btc_4h = make_bars(rising(60, 100, 0.1), symbol="BTC/USD", tf="4h")
    btc_1h = make_bars(rising(30, 100, 0.05), symbol="BTC/USD")
    alt = make_bars(sine_range(90, 100, 0.8), symbol="ETH/USD")
    now = datetime(2026, 6, 20, tzinfo=timezone.utc)
    result = evaluate("ETH/USD", alt, (), btc_4h, btc_1h, (), tmp_cfg, now)
    assert result.signal.side is None
    assert result.signal.strategy != "sma_trend"
    assert result.signal.strategy != "mean_reversion"
    assert result.decision.action == Action.SKIP
