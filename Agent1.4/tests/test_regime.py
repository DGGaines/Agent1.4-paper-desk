from datetime import datetime, timezone

from agent1.strategy.engine import evaluate
from agent1.strategy.regime import btc_24h_change_pct, classify
from agent1.types import Funding, RegimeName, Side
from tests.conftest import falling, make_bars, rising, sine_range, tight


def _breakout_daily(n=220, base=100.0):
    prior = [base + (i % 3) * 0.2 for i in range(n - 1)]
    return prior + [max(prior[-20:]) + 5.0]


def test_risk_off_blocks_entries(tmp_cfg):
    """RISK_OFF still blocks. No new entries."""
    btc_4h = make_bars(falling(60, 200, 1.0), symbol="BTC/USD", tf="4h")
    btc_1h = make_bars(falling(30, 180, 0.2), symbol="BTC/USD")
    alt = make_bars(rising(40, 100, 0.1), symbol="ETH/USD")
    now = datetime(2026, 6, 10, tzinfo=timezone.utc)
    result = evaluate("ETH/USD", alt, (), btc_4h, btc_1h, (), tmp_cfg, now)
    assert result.regime.name == RegimeName.RISK_OFF
    assert result.signal.side is None


def test_risk_off_on_hard_day_drop(tmp_cfg):
    # classify() still sees a hard day drop. evaluate() does not use it as a door.
    btc_4h = make_bars(rising(60, 100, 0.2), symbol="BTC/USD", tf="4h")
    btc_1h = make_bars([100.0] * 10 + [100.0 - i * 0.6 for i in range(20)], symbol="BTC/USD", tf="1h")
    assert (btc_1h[-1].close - btc_1h[-25].close) / btc_1h[-25].close <= -0.05
    alt = make_bars(_breakout_daily(), symbol="ETH/USD", tf="1d")
    now = datetime(2026, 6, 10, tzinfo=timezone.utc)
    from agent1.strategy.regime import classify
    r = classify(adx_value=28.0, bars=btc_1h, btc_4h=btc_4h, btc_1h=btc_1h, funding=(), cfg=tmp_cfg)
    assert r.name == RegimeName.RISK_OFF
    result = evaluate("ETH/USD", alt, (), btc_4h, btc_1h, (), tmp_cfg, now)
    assert result.signal.side is None
    assert result.regime.name == RegimeName.RISK_OFF


def test_no_buy_when_risk_off(tmp_cfg):
    btc_4h = make_bars(falling(55, 180, 1.2), symbol="BTC/USD", tf="4h")
    btc_1h = make_bars(falling(30, 120, 0.3), symbol="BTC/USD")
    alt = make_bars(rising(40, 100, 0.1), symbol="ETH/USD")
    now = datetime(2026, 6, 10, tzinfo=timezone.utc)
    result = evaluate("ETH/USD", alt, (), btc_4h, btc_1h, (), tmp_cfg, now)
    assert result.signal.side is None
    assert result.regime.name == RegimeName.RISK_OFF


def test_extreme_funding_mentioned_when_btc_weak(tmp_cfg):
    from agent1.strategy.regime import classify
    btc_4h = make_bars(falling(55, 180, 1.2), symbol="BTC/USD", tf="4h")
    btc_1h = make_bars(falling(30, 120, 0.3), symbol="BTC/USD")
    now = datetime(2026, 6, 10, tzinfo=timezone.utc)
    funding = (
        Funding("BTC/USDT:USDT", "okx", 0.002, now),
    )
    r = classify(adx_value=10.0, bars=btc_1h, btc_4h=btc_4h, btc_1h=btc_1h, funding=funding, cfg=tmp_cfg)
    assert r.extreme_funding
    assert "funding" in r.reason.lower()
    assert r.name == RegimeName.RISK_OFF



def test_missing_adx_is_not_trend(tmp_cfg):
    btc_4h = make_bars(rising(60, 100, 0.2), symbol="BTC/USD", tf="4h")
    btc_1h = make_bars(rising(30, 100, 0.1), symbol="BTC/USD")
    alt = make_bars(rising(8), symbol="ETH/USD")
    now = datetime(2026, 6, 10, tzinfo=timezone.utc)
    r = classify(
        adx_value=None,
        bars=alt,
        btc_4h=btc_4h,
        btc_1h=btc_1h,
        funding=(),
        cfg=tmp_cfg,
    )
    assert r.name != RegimeName.TREND
    result = evaluate("ETH/USD", alt, (), btc_4h, btc_1h, (), tmp_cfg, now)
    # 8 bars is not enough for a 20-day channel — skip, not a TREND classify.
    assert result.signal.side is None


def test_daily_24h_is_last_two_closes_not_twenty_four_bars():
    bars = make_bars([100.0] * 24 + [131.0, 131.8], symbol="ETH/USD", tf="1d")
    chg = btc_24h_change_pct(bars)
    assert chg is not None
    assert abs(chg - (131.8 - 131.0) / 131.0) < 1e-9
    assert abs(chg) < 0.05


def test_playbook_switch_is_donchian_only():
    from agent1.strategy import playbooks

    assert playbooks.SECOND_PLAYBOOK is None
    assert list(playbooks.PROVEN) == [playbooks.DONCHIAN]
    assert "sma_trend" not in playbooks.PROVEN
    assert "mean_reversion" not in playbooks.PROVEN
    assert playbooks.name_for(RegimeName.RISK_OFF) == "none"
    assert playbooks.name_for(RegimeName.TREND) == playbooks.DONCHIAN
    assert playbooks.name_for(RegimeName.RANGE) == playbooks.DONCHIAN
    assert playbooks.name_for(RegimeName.SQUEEZE) == playbooks.DONCHIAN


def test_hourly_24h_still_uses_twenty_four_hours():
    closes = [100.0] * 10 + [80.0] + [100.0] * 24
    bars = make_bars(closes, symbol="BTC/USD", tf="1h")
    chg = btc_24h_change_pct(bars)
    assert abs(chg - (100.0 - 80.0) / 80.0) < 1e-9
