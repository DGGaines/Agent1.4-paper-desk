"""Classify RISK_OFF / TREND / RANGE / SQUEEZE. Pure function of bars + funding."""

from __future__ import annotations

from typing import Sequence

from agent1.config import Config
from agent1.strategy import indicators as ind
from agent1.types import Bar, Funding, Regime, RegimeName


def btc_24h_change_pct(bars: Sequence[Bar]) -> float | None:
    """Close-to-close over one session. Daily bars use last two closes.

    Hourly bars still use the last 24 closed hours. None if the window is short.
    """
    if not bars:
        return None
    tf = getattr(bars[-1], "timeframe", "1h") or "1h"
    if tf in {"1d", "1D"}:
        if len(bars) < 2:
            return None
        prev = bars[-2].close
        last = bars[-1].close
    else:
        if len(bars) < 25:
            return None
        prev = bars[-25].close
        last = bars[-1].close
    if prev == 0.0:
        return None
    return (last - prev) / prev


def classify(
    *,
    adx_value: float | None,
    bars: Sequence[Bar],
    btc_4h: Sequence[Bar],
    btc_1h: Sequence[Bar],
    funding: Sequence[Funding],
    cfg: Config,
) -> Regime:
    """
    RISK_OFF is market-wide (BTC). TREND/RANGE/SQUEEZE are per-pair (that pair's ADX/width).
    Extreme funding is annotated; it only joins RISK_OFF when BTC is already weak.
    """
    sma_p = cfg.btc_gate.sma_period
    btc_closes = ind.closes_of(btc_4h)
    btc_sma = ind.sma(btc_closes, sma_p)
    btc_close = btc_4h[-1].close if btc_4h else 0.0
    below = bool(btc_sma is not None and btc_4h and btc_close < btc_sma)
    day_chg = btc_24h_change_pct(btc_1h)
    day_chg_v = day_chg if day_chg is not None else 0.0
    hard_down = day_chg is not None and day_chg <= cfg.btc_gate.hard_day_drop_pct

    extreme = False
    fund_note = "no funding print"
    if funding:
        # Use the most extreme absolute 8h rate we have; funding is regime color, not a trade.
        worst = max(funding, key=lambda f: abs(f.rate))
        extreme = abs(worst.rate) > cfg.regime.extreme_funding_abs
        fund_note = (
            f"{worst.venue} {worst.symbol} funding {worst.rate:.4%} per 8h"
            + (" — extreme" if extreme else "")
        )

    btc_weak = below or hard_down
    adx_v = adx_value if adx_value is not None else 0.0

    if btc_weak:
        bits = []
        if below and btc_sma is not None:
            bits.append(f"BTC 4h close {btc_close:.2f} is below SMA{sma_p} {btc_sma:.2f}")
        if hard_down:
            bits.append(f"BTC 24h change {day_chg_v:.2%} is at or below {cfg.btc_gate.hard_day_drop_pct:.0%}")
        if extreme:
            bits.append(f"funding is one-sided ({fund_note}) on top of weak BTC")
        return Regime(
            name=RegimeName.RISK_OFF,
            reason="; ".join(bits) + ". No new entries. Exits still run.",
            adx=adx_v,
            btc_below_sma50_4h=below,
            btc_day_change_pct=day_chg_v,
            squeeze=False,
            extreme_funding=extreme,
            funding_note=fund_note,
        )

    if btc_sma is None:
        # Missing BTC 4h tape is not "BTC is fine." Fail closed: no new buys.
        return Regime(
            name=RegimeName.RISK_OFF,
            reason=(
                f"BTC 4h SMA{sma_p} not ready — missing tape is not a healthy BTC. "
                "No new entries (fail closed). Exits still run."
            ),
            adx=adx_v,
            btc_below_sma50_4h=False,
            btc_day_change_pct=day_chg_v,
            squeeze=False,
            extreme_funding=extreme,
            funding_note=fund_note,
        )

    highs = ind.highs_of(bars)
    lows = ind.lows_of(bars)
    closes = ind.closes_of(bars)
    look = cfg.regime.squeeze_lookback
    dc_hist = ind.width_history(highs, lows, closes, cfg.strategy.donchian_entry, look, "donchian")
    bb_hist = ind.width_history(highs, lows, closes, cfg.strategy.bb_period, look, "bb", cfg.strategy.bb_std)
    dc_now = dc_hist[-1] if dc_hist else None
    bb_now = bb_hist[-1] if bb_hist else None
    squeeze = False
    if adx_value is not None and adx_value < cfg.regime.adx_trend_min:
        dc_sq = dc_now is not None and ind.in_lowest_quartile(dc_now, dc_hist)
        bb_sq = bb_now is not None and ind.in_lowest_quartile(bb_now, bb_hist)
        squeeze = dc_sq or bb_sq

    if squeeze:
        return Regime(
            name=RegimeName.SQUEEZE,
            reason=(
                f"ADX {adx_v:.1f} < {cfg.regime.adx_trend_min:.0f} and channel width is in the "
                f"lowest quartile of the last {look} bars. Only a Donchian breakout may buy."
                + (f" {fund_note}." if extreme else "")
            ),
            adx=adx_v,
            btc_below_sma50_4h=False,
            btc_day_change_pct=day_chg_v,
            squeeze=True,
            extreme_funding=extreme,
            funding_note=fund_note,
        )

    if adx_value is None:
        return Regime(
            name=RegimeName.RANGE,
            reason=(
                "ADX is not ready — missing ADX is not TREND. "
                "Only a Donchian breakout may buy."
                + (f" {fund_note}." if extreme else "")
            ),
            adx=0.0,
            btc_below_sma50_4h=False,
            btc_day_change_pct=day_chg_v,
            squeeze=False,
            extreme_funding=extreme,
            funding_note=fund_note,
        )

    if adx_value < cfg.regime.adx_trend_min:
        return Regime(
            name=RegimeName.RANGE,
            reason=(
                f"ADX {adx_v:.1f} < {cfg.regime.adx_trend_min:.0f} and the channel is not squeezed. "
                f"Only a Donchian breakout may buy."
                + (f" {fund_note}." if extreme else "")
            ),
            adx=adx_v,
            btc_below_sma50_4h=False,
            btc_day_change_pct=day_chg_v,
            squeeze=False,
            extreme_funding=extreme,
            funding_note=fund_note,
        )

    why = (
        f"ADX {adx_v:.1f} >= {cfg.regime.adx_trend_min:.0f} and BTC is not weak. "
        f"Only a Donchian breakout may buy."
    )
    if extreme:
        why += f" {fund_note} — still allowed, but noted."
    return Regime(
        name=RegimeName.TREND,
        reason=why,
        adx=adx_v,
        btc_below_sma50_4h=False,
        btc_day_change_pct=day_chg_v,
        squeeze=False,
        extreme_funding=extreme,
        funding_note=fund_note,
    )
