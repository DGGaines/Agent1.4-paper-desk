from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from agent1.xmoney import accrue, parse_apy_from_html, view

CHI = ZoneInfo("America/Chicago")
P = 25225.23
APY = 0.06
DAILY = P * APY / 365.0


def test_apy_parser_picks_the_six_percent_print():
    html = "Up to 6.00% APY. Premium+ users are eligible for 6.00% APY."
    assert parse_apy_from_html(html) == 0.06
    assert parse_apy_from_html("no rates here") is None


def test_balance_and_lifetime_do_not_eat_daily_interest():
    as_of = datetime(2026, 8, 21, 0, 0, 0, tzinfo=CHI)
    now = datetime(2026, 8, 21, 11, 15, 0, tzinfo=CHI)
    a = accrue(
        principal=P,
        lifetime_at_snapshot=0.23,
        as_of=as_of,
        now=now,
        apy=APY,
        month_posted=47.10,
        month_as_of=as_of,
    )
    assert a.live_balance_usd == P
    assert a.lifetime_usd == 0.23
    assert abs(a.this_month_usd - (47.10 + a.today_usd)) < 1e-9
    assert abs(a.daily_rate_usd - DAILY) < 1e-9
    assert a.today_usd > 0
    assert a.today_usd < DAILY


def test_this_hour_is_zero_at_the_hour_and_rolls():
    as_of = datetime(2026, 8, 21, 0, 0, 0, tzinfo=CHI)
    now = datetime(2026, 8, 21, 8, 30, 0, tzinfo=CHI)
    a = accrue(principal=36500.0, lifetime_at_snapshot=0.0, as_of=as_of, now=now, apy=0.10)
    assert abs(a.this_hour_usd - (10.0 / 48.0)) < 1e-9
    assert abs(a.today_usd - (10.0 * 8.5 / 24.0)) < 1e-9
    top = datetime(2026, 8, 21, 9, 0, 0, tzinfo=CHI)
    b = accrue(principal=36500.0, lifetime_at_snapshot=0.0, as_of=as_of, now=top, apy=0.10)
    assert b.this_hour_usd == 0.0
    assert abs(b.today_usd - (10.0 * 9.0 / 24.0)) < 1e-9


def test_midnight_rolls_today_into_month():
    posted_day = datetime(2026, 8, 21, 0, 0, 0, tzinfo=CHI)
    now = datetime(2026, 8, 22, 0, 1, 0, tzinfo=CHI)
    a = accrue(
        principal=P,
        lifetime_at_snapshot=0.23,
        as_of=posted_day,
        now=now,
        apy=APY,
        month_posted=47.10,
        month_as_of=posted_day,
    )
    assert abs(a.this_month_usd - (47.10 + DAILY + a.today_usd)) < 1e-6
    assert a.live_balance_usd == P
    assert a.lifetime_usd == 0.23


def test_month_roll_credits_balance_on_the_first():
    """Terms: accrue daily for full calendar days; credit monthly after the month closes."""
    posted_day = datetime(2026, 8, 21, 0, 0, 0, tzinfo=CHI)
    first = datetime(2026, 9, 1, 0, 1, 0, tzinfo=CHI)
    a = accrue(
        principal=P,
        lifetime_at_snapshot=0.23,
        as_of=posted_day,
        now=first,
        apy=APY,
        month_posted=47.10,
        month_as_of=posted_day,
    )
    # Aug 21–31 inclusive = 11 closed days after the $47.10 snapshot
    credit = 47.10 + DAILY * 11
    assert abs(a.live_balance_usd - (P + credit)) < 1e-6
    assert abs(a.lifetime_usd - (0.23 + credit)) < 1e-6
    assert abs(a.this_month_usd - a.today_usd) < 1e-9
    assert a.live_balance_usd > P


def test_skipped_month_still_credits_each_closed_month():
    posted_day = datetime(2026, 8, 21, 0, 0, 0, tzinfo=CHI)
    oct1 = datetime(2026, 10, 1, 0, 1, 0, tzinfo=CHI)
    a = accrue(
        principal=P,
        lifetime_at_snapshot=0.23,
        as_of=posted_day,
        now=oct1,
        apy=APY,
        month_posted=47.10,
        month_as_of=posted_day,
    )
    august = 47.10 + DAILY * 11
    september = DAILY * 30
    credit = august + september
    assert abs(a.live_balance_usd - (P + credit)) < 1e-6
    assert abs(a.this_month_usd - a.today_usd) < 1e-9




def test_today_does_not_count_before_snapshot():
    as_of = datetime(2026, 8, 20, 15, 0, 0, tzinfo=CHI)
    now = datetime(2026, 8, 20, 16, 0, 0, tzinfo=CHI)
    a = accrue(principal=36500.0, lifetime_at_snapshot=1.0, as_of=as_of, now=now, apy=0.10)
    assert abs(a.today_usd - (10.0 / 24.0)) < 1e-9
    assert abs(a.this_hour_usd - 0.0) < 1e-9
    assert a.lifetime_usd == 1.0


def test_view_rolls_from_json(tmp_cfg):
    dest = tmp_cfg.data_dir / "x_money.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(
        '{"principal_usd": 25225.23, "as_of": "2026-08-21T00:00:00",'
        ' "lifetime_earnings_usd": 0.23, "month_posted_usd": 47.10,'
        ' "month_as_of": "2026-08-21"}\n',
        encoding="utf-8",
    )
    now = datetime(2026, 8, 21, 12, 0, 0, tzinfo=CHI)
    v = view(tmp_cfg, now, apy=0.06, apy_as_of="2026-07-27", apy_source="test")
    assert v.configured
    assert v.live_balance_usd == 25225.23
    assert v.lifetime_usd == 0.23
    assert abs(v.this_month_usd - (47.10 + v.today_usd)) < 1e-9
    assert v.today_usd > 0
    assert v.this_hour_usd == 0.0
    half = now + timedelta(minutes=30)
    v2 = view(tmp_cfg, half, apy=0.06, apy_as_of="2026-07-27", apy_source="test")
    assert v2.this_hour_usd > v.this_hour_usd
    assert v2.today_usd > v.today_usd
    assert v2.this_month_usd > v.this_month_usd
    assert v2.live_balance_usd == v.live_balance_usd


def test_missing_json_is_unconfigured(tmp_cfg):
    now = datetime(2026, 8, 21, 12, 0, 0, tzinfo=CHI)
    v = view(tmp_cfg, now, apy=0.06)
    assert v.configured is False
    assert v.today_usd == 0.0
