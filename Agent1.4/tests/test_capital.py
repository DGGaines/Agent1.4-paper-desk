from datetime import datetime, timedelta, timezone

from agent1.risk.engine import (
    assess_capital,
    can_enter,
    deep_stop_floor,
    sit_floor,
    sit_window_start,
    slot_usd,
)
from agent1.types import Book, CapitalMode, DayState, FlattenNowEquity, Mark, RegimeName, Side, Signal


def test_preserve_halves_the_slot(tmp_cfg):
    flat = FlattenNowEquity(4000, 4000, (), True)  # 80% of 5000
    cap = assess_capital(flat, 5000, False, tmp_cfg)
    assert cap.mode == CapitalMode.PRESERVE
    assert "preservation" in cap.reason.lower() or "85%" in cap.reason or "below" in cap.reason
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    day = DayState("2026-06-01", 5000, False, 0, False, -1000)
    v = can_enter(
        signal=Signal("ETH/USD", Side.BUY, "bo", "donchian_breakout", 2.0),
        cfg=tmp_cfg,
        day=day,
        capital=cap,
        flat=flat,
        positions=(),
        locks=(),
        now=now,
        btc_regime=RegimeName.TREND,
        kraken_listed=True,
        entries_this_bar=0,
        open_seats=15,
        mark=Mark("ETH/USD", 100.0, ("kraken", "coinbase"), now),
        book=Book("ETH/USD", "kraken", 99.8, 100.2, now),
    )
    # Preserve halves the slot. Clock also passes allocated, which sits when underwater.
    assert v.allowed, v.reason
    assert slot_usd(4000, tmp_cfg, True) == slot_usd(4000, tmp_cfg, False) * 0.5


def _try_enter(tmp_cfg, equity, allocated=5000.0, window_peak=None):
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    flat = FlattenNowEquity(equity, equity, (), True)
    cap = assess_capital(flat, allocated, False, tmp_cfg)
    return can_enter(
        signal=Signal("ETH/USD", Side.BUY, "bo", "donchian_breakout", 2.0),
        cfg=tmp_cfg,
        day=DayState("2026-06-01", allocated, False, 0, False, -100),
        capital=cap,
        flat=flat,
        positions=(),
        locks=(),
        now=now,
        btc_regime=RegimeName.TREND,
        kraken_listed=True,
        entries_this_bar=0,
        open_seats=15,
        allocated=allocated,
        window_peak=window_peak,
        mark=Mark("ETH/USD", 100.0, ("kraken", "coinbase"), now),
        book=Book("ETH/USD", "kraken", 99.8, 100.2, now),
    )


def test_real_drawdown_sits(tmp_cfg):
    """5% off the window high stops new seats."""
    v = _try_enter(tmp_cfg, 4700.0, window_peak=5000.0)
    assert not v.allowed
    assert "drawdown" in v.reason.lower()
    assert f"{tmp_cfg.risk.sit_window_days}-day" in v.reason


def test_small_dent_does_not_freeze_the_book(tmp_cfg):
    """The Jan-1 replay froze for three months on a $70 loss. It must not again."""
    v = _try_enter(tmp_cfg, 4929.65, window_peak=5000.0)
    assert v.allowed, v.reason


def test_sit_measures_off_the_window_high_not_the_pile(tmp_cfg):
    """Up on the pile but 5% off the window high still sits."""
    v = _try_enter(tmp_cfg, 5700.0, window_peak=6000.0)
    assert not v.allowed
    assert _try_enter(tmp_cfg, 5800.0, window_peak=6000.0).allowed


def test_sit_line_is_never_an_all_time_peak(tmp_cfg):
    """The 2023-24 replay died in March 2023 because the peak never expired.

    Equity 5% under an OLD high must still trade, because only the rolling
    window feeds the floor. Nothing in the sit line remembers a stale peak.
    """
    old_high = 6000.0
    now_equity = 5000.0
    # The window has rolled past old_high; the window high is today's equity.
    v = _try_enter(tmp_cfg, now_equity, window_peak=now_equity)
    assert v.allowed, v.reason
    # Same equity measured against the stale high would have sat. That is the bug.
    assert sit_floor(tmp_cfg, old_high) > now_equity


def test_sit_floor_needs_a_window_high(tmp_cfg):
    assert sit_floor(tmp_cfg, 5000.0) == 5000.0 * (1 - tmp_cfg.risk.sit_drawdown_pct)
    assert sit_floor(tmp_cfg, None) is None
    assert sit_floor(tmp_cfg, 0.0) is None


def test_slow_grind_hits_the_deep_stop(tmp_cfg):
    """The rolling window cannot see a grind — its reference drifts down too.

    A book that bled from $5,000 to $3,700 one small step at a time never trips
    the 30-day line, because the 30-day high is right above it. The deep stop
    off the pile is the only thing that catches it.
    """
    ground_down = 3700.0
    # The window high is barely above today: a slow bleed, no recent spike.
    assert sit_floor(tmp_cfg, 3750.0) < ground_down, "rolling line cannot catch this"
    v = _try_enter(tmp_cfg, ground_down, allocated=5000.0, window_peak=3750.0)
    assert not v.allowed
    assert "needs a human" in v.reason


def test_deep_stop_is_measured_off_the_pile(tmp_cfg):
    pile = 5000.0
    floor = deep_stop_floor(tmp_cfg, pile)
    assert floor == pile * (1 - tmp_cfg.risk.deep_stop_pct)
    assert deep_stop_floor(tmp_cfg, None) is None
    assert deep_stop_floor(tmp_cfg, 0.0) is None
    # A dollar above the floor still trades. The stop is a floor, not a zone.
    assert _try_enter(tmp_cfg, floor + 1.0, allocated=pile, window_peak=floor + 1.0).allowed


def test_deep_stop_is_deeper_than_the_sit_line(tmp_cfg):
    """If they crossed, the terminal stop would fire before the temporary sit."""
    assert tmp_cfg.risk.deep_stop_pct > tmp_cfg.risk.sit_drawdown_pct


def test_money_moving_restarts_the_sit_window(tmp_cfg):
    """A bank/sweep/deposit makes older equity rows incomparable."""
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    plain = sit_window_start(tmp_cfg, now, None)
    assert plain == now - timedelta(days=tmp_cfg.risk.sit_window_days)
    moved = now - timedelta(days=2)
    assert sit_window_start(tmp_cfg, now, moved) == moved
    stale = now - timedelta(days=365)
    assert sit_window_start(tmp_cfg, now, stale) == plain


def test_losing_yesterday_does_not_loosen(tmp_cfg):
    flat = FlattenNowEquity(5000, 5000, (), True)
    cap = assess_capital(flat, 5000, True, tmp_cfg)
    assert "yesterday" in cap.reason.lower()
    assert cap.mode == CapitalMode.NORMAL



def test_capital_mode_normal_is_not_preserve():
    assert CapitalMode.NORMAL != CapitalMode.PRESERVE
    assert CapitalMode.NORMAL == "normal"
    assert CapitalMode.PRESERVE == "preserve"
