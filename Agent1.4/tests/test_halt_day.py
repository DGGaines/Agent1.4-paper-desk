from datetime import datetime, timezone

from agent1.risk.engine import apply_daily_halt, roll_day
from agent1.types import DayState


def test_utc_day_halt_does_not_carry(tmp_cfg):
    d1 = datetime(2026, 6, 1, 23, 0, tzinfo=timezone.utc)
    day = roll_day(None, d1, 5000, 5000)
    day = apply_daily_halt(day, 4500, tmp_cfg)  # -10%
    assert day.halted
    d2 = datetime(2026, 6, 2, 0, 5, tzinfo=timezone.utc)
    nxt = roll_day(day, d2, 4500, 5000)
    assert nxt.utc_date == "2026-06-02"
    assert nxt.halted is False
    assert nxt.yesterday_lost is True


def test_halt_stays_after_same_day_bounce(tmp_cfg):
    from agent1.risk.engine import assess_capital, can_enter
    from agent1.types import FlattenNowEquity, Mark, RegimeName, Side, Signal

    d1 = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    day = roll_day(None, d1, 5000, 5000)
    day = apply_daily_halt(day, 4500, tmp_cfg)  # -10%
    assert day.halted
    day = apply_daily_halt(day, 5100, tmp_cfg)  # same UTC date, equity recovered
    assert day.halted is True
    flat = FlattenNowEquity(5100, 5100, (), True)
    cap = assess_capital(flat, 5000, False, tmp_cfg)
    v = can_enter(
        signal=Signal("ETH/USD", Side.BUY, "test", "sma_trend", 1.0),
        cfg=tmp_cfg,
        day=day,
        capital=cap,
        flat=flat,
        positions=(),
        locks=(),
        now=d1,
        btc_regime=RegimeName.TREND,
        kraken_listed=True,
        entries_this_bar=0,
        open_seats=15,
        mark=Mark("ETH/USD", 100.0, ("kraken", "coinbase"), d1),
    )
    assert not v.allowed
    assert "halt" in v.reason.lower()
