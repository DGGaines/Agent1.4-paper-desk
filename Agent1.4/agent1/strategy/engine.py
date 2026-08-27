"""Pure strategy engine: bars + snapshot in, StrategyResult out. No I/O."""

from __future__ import annotations

from datetime import datetime
from typing import Sequence

from agent1.config import Config
from agent1.strategy import indicators as ind
from agent1.strategy import playbooks
from agent1.strategy.regime import classify
from agent1.types import (
    Action,
    Bar,
    Decision,
    Funding,
    Regime,
    Signal,
    StrategyResult,
)


def _idle(symbol: str, regime: Regime, reason: str, as_of: datetime, strategy: str) -> StrategyResult:
    sig = Signal(symbol=symbol, side=None, reason=reason, strategy=strategy, strength=0.0)
    dec = Decision(
        as_of=as_of,
        symbol=symbol,
        regime=regime.name,
        strategy=strategy,
        action=Action.SKIP,
        reason=reason,
        details=regime.reason,
    )
    return StrategyResult(signal=sig, decision=dec, regime=regime)


def evaluate(
    symbol: str,
    bars: Sequence[Bar],
    bars_4h: Sequence[Bar],
    btc_4h: Sequence[Bar],
    btc_1h: Sequence[Bar],
    funding: Sequence[Funding],
    cfg: Config,
    as_of: datetime,
) -> StrategyResult:
    """
    RISK_OFF still blocks. Otherwise the proven playbook for that regime proposes.
    Today that playbook is daily Donchian 20/10 + SMA200. TREND SMA and
    mean-reversion are not buy doors. 1.5 grows here: name_for() may later
    return a second registered playbook when Donchian should sit.
    """
    highs = ind.highs_of(bars)
    lows = ind.lows_of(bars)
    closes = ind.closes_of(bars)
    adx_v = ind.adx(highs, lows, closes, cfg.regime.adx_period) if bars else None
    regime = classify(
        adx_value=adx_v,
        bars=bars,
        btc_4h=btc_4h,
        btc_1h=btc_1h,
        funding=funding,
        cfg=cfg,
    )
    book = playbooks.name_for(regime.name)
    if book == "none":
        return _idle(symbol, regime, "RISK_OFF — no new entries", as_of, "none")
    if not bars:
        return _idle(symbol, regime, "no closed bars", as_of, book)
    propose = playbooks.PROVEN[book]
    return propose(symbol, bars, bars_4h, regime, cfg, as_of)
