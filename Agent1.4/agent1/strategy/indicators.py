"""Indicator math. Stdlib only. Returns None when a window is not ready — never a guessed value."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Sequence

from agent1.types import Bar


def sma(values: Sequence[float], period: int) -> float | None:
    if period <= 0 or len(values) < period:
        return None
    window = values[-period:]
    return sum(window) / float(period)


def stdev_pop(values: Sequence[float], period: int) -> float | None:
    """Population stdev (Bollinger convention)."""
    if period <= 1 or len(values) < period:
        return None
    window = values[-period:]
    mean = sum(window) / float(period)
    var = sum((x - mean) ** 2 for x in window) / float(period)
    return var ** 0.5


def wilder_smooth(values: Sequence[float], period: int) -> tuple[float, ...]:
    if period <= 0 or len(values) < period:
        return ()
    first = sum(values[:period]) / float(period)
    out = [first]
    for i in range(period, len(values)):
        out.append((out[-1] * (period - 1) + values[i]) / float(period))
    return tuple(out)


def true_ranges(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float]) -> tuple[float, ...]:
    if not (len(highs) == len(lows) == len(closes)):
        raise ValueError("highs/lows/closes length mismatch")
    out: list[float] = []
    for i, (h, lo) in enumerate(zip(highs, lows)):
        if i == 0:
            out.append(h - lo)
            continue
        prev_c = closes[i - 1]
        out.append(max(h - lo, abs(h - prev_c), abs(lo - prev_c)))
    return tuple(out)


def atr(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    period: int = 14,
) -> float | None:
    """Wilder ATR. None until `period` true ranges exist. Never a guessed value."""
    if period <= 0 or len(closes) < period + 1:
        return None
    trs = true_ranges(highs, lows, closes)
    sm = wilder_smooth(trs, period)
    if not sm:
        return None
    return sm[-1]


def plus_minus_dm(
    highs: Sequence[float],
    lows: Sequence[float],
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    plus: list[float] = []
    minus: list[float] = []
    for i in range(1, len(highs)):
        up = highs[i] - highs[i - 1]
        down = lows[i - 1] - lows[i]
        plus.append(up if up > down and up > 0.0 else 0.0)
        minus.append(down if down > up and down > 0.0 else 0.0)
    return tuple(plus), tuple(minus)


def adx(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    period: int = 14,
) -> float | None:
    """Wilder ADX. Needs roughly 2*period bars of directional movement."""
    if len(closes) < period * 2:
        return None
    plus_dm, minus_dm = plus_minus_dm(highs, lows)
    trs = true_ranges(highs, lows, closes)[1:]  # align with DM (from bar 1)
    atr_s = wilder_smooth(trs, period)
    p_s = wilder_smooth(plus_dm, period)
    m_s = wilder_smooth(minus_dm, period)
    if not atr_s or len(atr_s) != len(p_s) or len(p_s) != len(m_s):
        return None
    dxs: list[float] = []
    for a, p, m in zip(atr_s, p_s, m_s):
        if a == 0.0:
            dxs.append(0.0)
            continue
        pdi = 100.0 * p / a
        mdi = 100.0 * m / a
        s = pdi + mdi
        dxs.append(0.0 if s == 0.0 else 100.0 * abs(pdi - mdi) / s)
    adxs = wilder_smooth(dxs, period)
    return adxs[-1] if adxs else None


def adx_series(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    period: int = 14,
) -> tuple[float, ...]:
    """Full ADX series (aligned to the last len(adx) bars). Used to test 'ADX rising'."""
    if len(closes) < period * 2:
        return ()
    plus_dm, minus_dm = plus_minus_dm(highs, lows)
    trs = true_ranges(highs, lows, closes)[1:]
    atr_s = wilder_smooth(trs, period)
    p_s = wilder_smooth(plus_dm, period)
    m_s = wilder_smooth(minus_dm, period)
    dxs: list[float] = []
    for a, p, m in zip(atr_s, p_s, m_s):
        if a == 0.0:
            dxs.append(0.0)
            continue
        pdi = 100.0 * p / a
        mdi = 100.0 * m / a
        s = pdi + mdi
        dxs.append(0.0 if s == 0.0 else 100.0 * abs(pdi - mdi) / s)
    return wilder_smooth(dxs, period)


def bollinger(
    closes: Sequence[float],
    period: int = 20,
    k: float = 2.0,
) -> tuple[float, float, float] | None:
    mid = sma(closes, period)
    sd = stdev_pop(closes, period)
    if mid is None or sd is None:
        return None
    return (mid + k * sd, mid, mid - k * sd)


def bb_width_pct(closes: Sequence[float], period: int = 20, k: float = 2.0) -> float | None:
    band = bollinger(closes, period, k)
    if band is None:
        return None
    upper, mid, lower = band
    if mid == 0.0:
        return None
    return (upper - lower) / mid


def donchian(highs: Sequence[float], lows: Sequence[float], period: int) -> tuple[float, float] | None:
    if period <= 0 or len(highs) < period or len(lows) < period:
        return None
    return (max(highs[-period:]), min(lows[-period:]))


def donchian_width_pct(highs: Sequence[float], lows: Sequence[float], period: int) -> float | None:
    ch = donchian(highs, lows, period)
    if ch is None:
        return None
    hi, lo = ch
    mid = (hi + lo) / 2.0
    if mid == 0.0:
        return None
    return (hi - lo) / mid


def width_history(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    period: int,
    lookback: int,
    kind: str,
    bb_k: float = 2.0,
) -> tuple[float, ...]:
    """Recent width% values ending at the last bar. Used for squeeze quartile."""
    n = len(closes)
    start = max(period, n - lookback)
    out: list[float] = []
    for end in range(start, n + 1):
        if kind == "donchian":
            w = donchian_width_pct(highs[:end], lows[:end], period)
        else:
            w = bb_width_pct(closes[:end], period, bb_k)
        if w is not None:
            out.append(w)
    return tuple(out)


def in_lowest_quartile(current: float, history: Sequence[float]) -> bool:
    if len(history) < 4:
        return False
    ordered = sorted(history)
    # quartile index: 25th percentile of the recent window
    q_idx = max(0, int(len(ordered) * 0.25) - 1)
    threshold = ordered[q_idx]
    return current <= threshold


def closes_of(bars: Sequence[Bar]) -> tuple[float, ...]:
    return tuple(b.close for b in bars)


def highs_of(bars: Sequence[Bar]) -> tuple[float, ...]:
    return tuple(b.high for b in bars)


def lows_of(bars: Sequence[Bar]) -> tuple[float, ...]:
    return tuple(b.low for b in bars)


def volumes_of(bars: Sequence[Bar]) -> tuple[float, ...]:
    return tuple(b.volume for b in bars)


def resample_to_4h(bars: Sequence[Bar]) -> tuple[Bar, ...]:
    """Bucket 1h closed bars onto UTC 4h boundaries (00/04/08/12/16/20). Drop incomplete buckets."""
    buckets: dict[datetime, list[Bar]] = {}
    for b in bars:
        if not b.closed:
            continue
        hour = b.open_time.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
        bucket = hour.replace(hour=(hour.hour // 4) * 4)
        buckets.setdefault(bucket, []).append(b)
    out: list[Bar] = []
    for start in sorted(buckets):
        group = buckets[start]
        # A complete 4h bucket needs 4 hourly bars.
        if len(group) < 4:
            continue
        group = sorted(group, key=lambda x: x.open_time)
        first, last = group[0], group[-1]
        out.append(
            Bar(
                symbol=first.symbol,
                timeframe="4h",
                open_time=start,
                close_time=start + timedelta(hours=4),
                open=first.open,
                high=max(x.high for x in group),
                low=min(x.low for x in group),
                close=last.close,
                volume=sum(x.volume for x in group),
                closed=True,
            )
        )
    return tuple(out)
