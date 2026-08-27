from agent1.ledger import merge_quotes, view


def test_missing_ledger_is_unconfigured(tmp_cfg):
    v = view(tmp_cfg, {})
    assert v.configured is False
    assert v.holdings == ()


def test_ledger_values_holdings_off_the_tape(tmp_cfg):
    dest = tmp_cfg.data_dir / "ledger.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(
        '{"device":"Ledger","as_of":"2026-08-20","holdings":['
        '{"asset":"XRP","qty":1000},{"asset":"XLM","qty":2000},{"asset":"HBAR","qty":5000}]}',
        encoding="utf-8",
    )
    quotes = {
        "XRP": {"price": 0.50, "change_pct": 0.01},
        "XLM": {"price": 0.10, "change_pct": -0.02},
        "HBAR": {"price": 0.05, "change_pct": 0.0},
    }
    v = view(tmp_cfg, quotes)
    assert v.configured
    by = {h.asset: h for h in v.holdings}
    assert abs(by["XRP"].usd - 500.0) < 1e-9
    assert abs(by["XLM"].usd - 200.0) < 1e-9
    assert abs(by["HBAR"].usd - 250.0) < 1e-9
    assert abs(v.total_usd - 950.0) < 1e-9


def test_yahoo_wins_gecko_fills_holes():
    yahoo = {"MOG": {"price": None}, "XRP": {"price": 0.5, "change_pct": 0.01}}
    gecko = {
        "MOG": {"name": "MOG", "price": 0.0000001, "change_pct": 0.1, "spark": []},
        "XRP": {"name": "XRP", "price": 9.99, "change_pct": 0.5, "spark": []},
    }
    m = merge_quotes(yahoo, gecko)
    assert abs(m["MOG"]["price"] - 0.0000001) < 1e-12
    assert abs(m["XRP"]["price"] - 0.5) < 1e-12


def test_header_is_listed_marks_not_frozen_home(tmp_cfg):
    dest = tmp_cfg.data_dir / "ledger.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(
        '{"home_total_usd": 20537.50, "holdings":[{"asset":"LTC","qty":3}]}',
        encoding="utf-8",
    )
    v = view(tmp_cfg, {"LTC": {"price": 48.0, "change_pct": 0.03}})
    assert abs(v.listed_usd - 144.0) < 1e-9
    assert abs(v.total_usd - 144.0) < 1e-9
    assert abs(v.home_total_usd - 20537.50) < 1e-9
    assert v.shot_change_pct is not None
    assert v.shot_change_pct < 0
    assert abs(v.change_pct - 0.03) < 1e-9


def test_ledger_total_green_when_live_beats_home(tmp_cfg):
    dest = tmp_cfg.data_dir / "ledger.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(
        '{"home_total_usd": 100.0, "holdings":[{"asset":"LTC","qty":2}]}',
        encoding="utf-8",
    )
    v = view(tmp_cfg, {"LTC": {"price": 60.0, "change_pct": 0.1}})
    assert abs(v.total_usd - 120.0) < 1e-9
    assert abs(v.shot_change_pct - 0.20) < 1e-9
    assert abs(v.change_pct - 0.10) < 1e-9


def test_ledger_movers_are_core_bag(tmp_cfg):
    dest = tmp_cfg.data_dir / "ledger.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(
        '{"home_total_usd": 100.0, "holdings":['
        '{"asset":"XRP","qty":10},'
        '{"asset":"XLM","qty":10},'
        '{"asset":"HBAR","qty":10},'
        '{"asset":"BTC","qty":1},'
        '{"asset":"DOGE","qty":10},'
        '{"asset":"BNB","qty":10}'
        "]}",
        encoding="utf-8",
    )
    quotes = {
        "XRP": {"price": 1.0, "change_pct": 0.01},
        "XLM": {"price": 0.2, "change_pct": 0.01},
        "HBAR": {"price": 0.08, "change_pct": -0.02},
        "BTC": {"price": 70.0, "change_pct": 0.01},
        "DOGE": {"price": 0.1, "change_pct": 0.05},
        "BNB": {"price": 600.0, "change_pct": 0.50},
    }
    v = view(tmp_cfg, quotes)
    assert [h.asset for h in v.movers] == ["BTC", "XRP", "XLM", "HBAR", "DOGE"]
    assert "BNB" not in [h.asset for h in v.movers]
    assert v.movers[0].px == 70.0
    assert v.movers[1].px == 1.0


def test_usd_at_shot_when_qty_missing(tmp_cfg):
    dest = tmp_cfg.data_dir / "ledger.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(
        '{"home_total_usd": 20537.50, "holdings":['
        '{"asset":"XRP","qty":0,"usd_at_shot":14026.04},'
        '{"asset":"DOGE","qty":6555.0986155,"usd_at_shot":537.90}]}',
        encoding="utf-8",
    )
    v = view(
        tmp_cfg,
        {
            "DOGE": {"price": 0.0821, "change_pct": 0.15},
            "XRP": {"price": 3.0, "change_pct": 0.1},
        },
    )
    by = {h.asset: h for h in v.holdings}
    assert abs(by["XRP"].usd - 14026.04) < 1e-6
    assert by["XRP"].change_pct is None
    assert by["XRP"].px is None
    assert by["DOGE"].usd is not None
    assert by["DOGE"].change_pct is not None
    doge = 6555.0986155 * 0.0821
    assert abs(v.total_usd - (14026.04 + doge)) < 1e-4
    assert abs(v.home_total_usd - 20537.50) < 1e-9


def test_today_pct_is_usd_weighted_24h_not_vs_shot(tmp_cfg):
    dest = tmp_cfg.data_dir / "ledger.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(
        '{"home_total_usd": 100.0, "holdings":['
        '{"asset":"XRP","qty":70},{"asset":"BTC","qty":1}]}',
        encoding="utf-8",
    )
    v = view(
        tmp_cfg,
        {
            "XRP": {"price": 1.0, "change_pct": 0.20},
            "BTC": {"price": 30.0, "change_pct": 0.00},
        },
    )
    assert abs(v.total_usd - 100.0) < 1e-9
    ago = 70.0 / 1.20 + 30.0
    assert abs(v.day_usd - (100.0 - ago)) < 1e-9
    assert abs(v.change_pct - (100.0 - ago) / ago) < 1e-9
    assert abs(v.shot_change_pct - 0.0) < 1e-9
