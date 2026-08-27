"""Robustness nudge — NOT hyperopt.

Knock SMA200 / Donchian / ADX by ±10% and assert the engine still returns a typed
Regime + Signal. We do not search, score, or pick a winner.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

import pytest

from agent1.strategy.engine import evaluate
from agent1.types import Regime, RegimeName, Signal, StrategyResult
from tests.conftest import make_bars, rising, sine_range, tight


def _nudge(cfg, factor: float):
    """Scale SMA200, Donchian windows, and ADX by factor.

    Periods stay integers ≥ 2. Donchian exit stays shorter than entry.
    This is a knock, not a search.
    """

    def period(v: int) -> int:
        return max(2, int(round(v * factor)))

    s = cfg.strategy
    r = cfg.regime
    entry = period(s.donchian_entry)
    exit_n = period(s.donchian_exit)
    if exit_n >= entry:
        exit_n = max(2, entry - 1)
    return replace(
        cfg,
        strategy=replace(
            s,
            sma_trend=period(s.sma_trend),
            donchian_entry=entry,
            donchian_exit=exit_n,
            bb_period=period(s.bb_period),
        ),
        regime=replace(
            r,
            adx_period=period(r.adx_period),
            adx_trend_min=r.adx_trend_min * factor,
        ),
    )


def _assert_typed(result: StrategyResult) -> None:
    assert isinstance(result, StrategyResult)
    assert isinstance(result.regime, Regime)
    assert isinstance(result.signal, Signal)
    assert isinstance(result.regime.name, RegimeName)
    assert result.signal.symbol
    assert result.signal.reason


@pytest.mark.parametrize("factor", [0.9, 1.1])
@pytest.mark.parametrize("series", ["rising", "sine", "tight"])
def test_ten_percent_nudge_still_returns_regime_and_signal(tmp_cfg, factor, series):
    now = datetime(2026, 6, 20, tzinfo=timezone.utc)
    if series == "rising":
        alt = make_bars(rising(220, 100, 0.25), symbol="ETH/USD", volume=9000)
    elif series == "sine":
        alt = make_bars(sine_range(120, 100, 0.8), symbol="ETH/USD")
    else:
        alt = make_bars(tight(120, 100), symbol="ETH/USD")
    btc_4h = make_bars(rising(60, 100, 0.15), symbol="BTC/USD", tf="4h")
    btc_1h = make_bars(rising(40, 100, 0.05), symbol="BTC/USD")
    nudged = _nudge(tmp_cfg, factor)
    result = evaluate("ETH/USD", alt, (), btc_4h, btc_1h, (), nudged, now)
    _assert_typed(result)


def test_nudge_is_not_a_search(tmp_cfg):
    """A ±10% knock must not invent a fitness score or pick a winner."""
    now = datetime(2026, 6, 20, tzinfo=timezone.utc)
    alt = make_bars(rising(180, 80, 0.3), symbol="ETH/USD")
    btc_4h = make_bars(rising(55, 100, 0.1), symbol="BTC/USD", tf="4h")
    btc_1h = make_bars(rising(30, 100, 0.05), symbol="BTC/USD")
    left = evaluate("ETH/USD", alt, (), btc_4h, btc_1h, (), _nudge(tmp_cfg, 0.9), now)
    right = evaluate("ETH/USD", alt, (), btc_4h, btc_1h, (), _nudge(tmp_cfg, 1.1), now)
    _assert_typed(left)
    _assert_typed(right)
    # No ranking: both results are valid even if they disagree.
    assert left.regime.name in RegimeName
    assert right.regime.name in RegimeName
