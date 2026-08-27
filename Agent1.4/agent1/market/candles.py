"""Closed bars only. Skip REST while the same candle is forming. Evict on a clock jump."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from agent1.types import Bar, CandleKey


def timeframe_delta(tf: str) -> timedelta:
    if tf.endswith("h") and tf[:-1].isdigit():
        return timedelta(hours=int(tf[:-1]))
    if tf.endswith("m") and tf[:-1].isdigit():
        return timedelta(minutes=int(tf[:-1]))
    if tf.endswith("d") and tf[:-1].isdigit():
        return timedelta(days=int(tf[:-1]))
    raise ValueError(f"unsupported timeframe {tf!r}")


def floor_open(now: datetime, tf: str) -> datetime:
    utc = now.astimezone(timezone.utc)
    step = timeframe_delta(tf)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    n = (utc - epoch) // step
    return epoch + n * step


def last_closed_open(now: datetime, tf: str) -> datetime:
    """The open time of the most recently closed candle."""
    current = floor_open(now, tf)
    return current - timeframe_delta(tf)


def as_candle_key(bar: Bar) -> CandleKey:
    return CandleKey(symbol=bar.symbol, timeframe=bar.timeframe, close_time=bar.close_time)


def only_closed(bars: tuple[Bar, ...]) -> tuple[Bar, ...]:
    return tuple(b for b in bars if b.closed)


class CandleCache:
    """In-process REST skip. Persistence of traded keys is the store's job."""

    def __init__(self) -> None:
        self._last_now: datetime | None = None
        self._fetched_closed: dict[tuple[str, str], datetime] = {}

    def evict_if_jumped(self, now: datetime, tf: str) -> None:
        if self._last_now is None:
            self._last_now = now
            return
        delta = now - self._last_now
        step = timeframe_delta(tf)
        # Backward clock or a jump of more than two candles: drop the skip cache.
        if delta < timedelta(0) or delta > step * 2:
            self._fetched_closed.clear()
        self._last_now = now

    def should_fetch(self, symbol: str, tf: str, now: datetime) -> bool:
        self.evict_if_jumped(now, tf)
        closed = last_closed_open(now, tf)
        prev = self._fetched_closed.get((symbol, tf))
        return prev != closed

    def mark_fetched(self, symbol: str, tf: str, closed_open: datetime) -> None:
        self._fetched_closed[(symbol, tf)] = closed_open
