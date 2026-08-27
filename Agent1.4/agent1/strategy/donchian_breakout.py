"""Daily Donchian 20/10: close clears prior 20-bar high; SMA200 gate.

Signal math uses closed bars only. A forming daily candle is tape, not a close.
"""

from __future__ import annotations

from typing import Sequence

from agent1.config import Config
from agent1.strategy import indicators as ind
from agent1.types import Action, Bar, Decision, Regime, Side, Signal, StrategyResult


STRATEGY = "donchian_breakout"


def _closed(bars: Sequence[Bar]) -> tuple[Bar, ...]:
    return tuple(b for b in bars if getattr(b, "closed", True))


def _skip(symbol: str, regime: Regime, reason: str, details: str, as_of) -> StrategyResult:
    sig = Signal(symbol=symbol, side=None, reason=reason, strategy=STRATEGY, strength=0.0)
    dec = Decision(
        as_of=as_of,
        symbol=symbol,
        regime=regime.name,
        strategy=STRATEGY,
        action=Action.SKIP,
        reason=reason,
        details=details,
    )
    return StrategyResult(signal=sig, decision=dec, regime=regime)


def sma200(bars: Sequence[Bar], cfg: Config) -> float | None:
    """SMA of cfg.strategy.sma_trend (200). None when the window is not ready."""
    return ind.sma(ind.closes_of(_closed(bars)), cfg.strategy.sma_trend)


def should_flatten_sma200(bars: Sequence[Bar], cfg: Config) -> bool:
    """Seated name: closed close under SMA200 flattens. Forming bar is ignored.

    Not enough closed bars is not a flatten.
    """
    closes = ind.closes_of(_closed(bars))
    ma = ind.sma(closes, cfg.strategy.sma_trend)
    if ma is None:
        return False
    return closes[-1] < ma


def propose(
    symbol: str,
    bars: Sequence[Bar],
    bars_4h: Sequence[Bar],
    regime: Regime,
    cfg: Config,
    as_of,
) -> StrategyResult:
    del bars_4h
    bars = _closed(bars)
    s = cfg.strategy
    n = s.donchian_entry
    closes = ind.closes_of(bars)
    highs = ind.highs_of(bars)
    if len(closes) < n + 2:
        return _skip(symbol, regime, "not enough bars for a 20-bar prior channel", "", as_of)
    ma = sma200(bars, cfg)
    if ma is None:
        return _skip(
            symbol,
            regime,
            f"not enough bars for SMA{s.sma_trend} — skip, not a buy",
            "",
            as_of,
        )
    last = closes[-1]
    if last <= ma:
        return _skip(
            symbol,
            regime,
            f"SMA{s.sma_trend} gate: close {last:.6g} is not above SMA {ma:.6g}",
            "No new buy under the 200-day average.",
            as_of,
        )
    prior_high = max(highs[-n - 1 : -1])
    if last <= prior_high:
        return _skip(
            symbol,
            regime,
            f"no breakout: close {last:.6g} has not cleared prior {n}-bar high {prior_high:.6g}",
            "Wait for the channel break.",
            as_of,
        )
    strength = (last - prior_high) / prior_high if prior_high else 0.0
    reason = (
        f"Donchian 20/10: close {last:.6g} broke prior {n}-bar high {prior_high:.6g}, "
        f"above SMA{s.sma_trend} {ma:.6g}"
    )
    if regime.extreme_funding:
        reason += f"; {regime.funding_note}"
    sig = Signal(symbol=symbol, side=Side.BUY, reason=reason, strategy=STRATEGY, strength=strength)
    dec = Decision(
        as_of=as_of,
        symbol=symbol,
        regime=regime.name,
        strategy=STRATEGY,
        action=Action.BUY,
        reason=reason,
        details=regime.reason,
    )
    return StrategyResult(signal=sig, decision=dec, regime=regime)


def should_exit_signal(bars: Sequence[Bar], cfg: Config) -> bool:
    """Closed close below the prior 10-bar low (Turtle System 1 exit). Forming bar is ignored."""
    n = cfg.strategy.donchian_exit
    closed = _closed(bars)
    lows = ind.lows_of(closed)
    closes = ind.closes_of(closed)
    if len(closes) < n + 1:
        return False
    prior_low = min(lows[-n - 1 : -1])
    return closes[-1] < prior_low


def should_exit_atr_trail(pos, bars: Sequence[Bar], cfg: Config) -> bool:
    """Close under high_water − k*ATR. Forming bar ignored. None ATR is not an exit."""
    closed = _closed(bars)
    closes = ind.closes_of(closed)
    highs = ind.highs_of(closed)
    lows = ind.lows_of(closed)
    a = ind.atr(highs, lows, closes, cfg.account.atr_period)
    if a is None or a <= 0:
        return False
    peak = pos.high_water if pos.high_water > 0 else pos.entry_price
    stop = peak - cfg.strategy.atr_trail_mult * a
    return closes[-1] < stop
