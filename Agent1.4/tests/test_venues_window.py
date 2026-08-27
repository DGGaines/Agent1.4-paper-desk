import pytest

from agent1.market.venues import _pct_24h


def test_venue_pct_uses_hourly_24_back_not_session_open():
    price = 100.0
    closes = [80.0] + [90.0] * 23 + [100.0]
    # 25 prints: index -25 is 80 (24h back), session open would be 90
    pct, usd = _pct_24h(price, closes, open_px=90.0)
    assert abs(pct - 0.25) < 1e-9
    assert abs(usd - 20.0) < 1e-9


def test_venue_pct_falls_back_to_open_if_hourly_short():
    pct, usd = _pct_24h(110.0, [110.0, 111.0], open_px=100.0)
    assert abs(pct - 0.10) < 1e-9
    assert abs(usd - 10.0) < 1e-9


def test_cube_fetchers_cover_all_named_venues():
    from agent1.market import venues

    for name in ("kraken", "coinbase", "okx", "kucoin", "gate", "bitstamp", "bitfinex"):
        assert name in venues._FETCH
        assert name in venues._EMPTY


def test_failed_fetch_keeps_last_print_live_then_stale_then_down():
    import time

    from agent1.market import venues

    now = time.time()
    live = {
        **venues._EMPTY["kraken"],
        "price": 70000.0,
        "btc": 70000.0,
        "alive": True,
        "feed_status": "live",
        "as_of_unix": now - 10,
    }
    old_fetch = dict(venues._FETCH)
    old_ts = venues._cache["ts"]
    old_rows = dict(venues._cache["rows"])
    old_busy = venues._cache["busy"]

    def boom():
        raise OSError("down")

    try:
        venues._FETCH = {name: boom for name in old_fetch}

        venues._cache["ts"] = 0.0
        venues._cache["rows"] = {"kraken": dict(live)}
        rows = venues.refresh()
        assert rows["kraken"]["feed_status"] == "live"
        assert rows["kraken"]["price"] == 70000.0
        assert rows["kraken"]["alive"] is True

        live["as_of_unix"] = now - 100
        venues._cache["ts"] = 0.0
        venues._cache["rows"] = {"kraken": dict(live)}
        rows = venues.refresh()
        assert rows["kraken"]["feed_status"] == "stale"
        assert rows["kraken"]["price"] == 70000.0
        assert rows["kraken"]["alive"] is False

        live["as_of_unix"] = now - 400
        venues._cache["ts"] = 0.0
        venues._cache["rows"] = {"kraken": dict(live)}
        rows = venues.refresh()
        assert rows["kraken"]["feed_status"] == "down"
        assert rows["kraken"]["price"] == 70000.0
        assert rows["kraken"]["alive"] is False
    finally:
        venues._FETCH = old_fetch
        venues._cache["ts"] = old_ts
        venues._cache["rows"] = old_rows
        venues._cache["busy"] = old_busy


def test_price_parser_does_not_eat_a_down_day():
    from agent1.market.venues import _n, _signed

    assert _n(70000.0) == 70000.0
    assert _n(-0.05) is None
    assert _n(0) is None
    assert _signed(-0.05) == -0.05
    assert _signed(0.0) == 0.0


def test_spark_does_not_invent_a_flat_session():
    from agent1.market.venues import _spark

    assert _spark([], 100.0) == []
    assert _spark([None, None], 100.0) == []
    line = _spark([90.0, 91.0, 99.0], 100.0)
    assert line[-1] == 100.0
    assert line[0] == 90.0
    assert line != [100.0, 100.0]


def test_bitfinex_keeps_a_down_day_and_hourly_spark(monkeypatch):
    from agent1.market import venues

    def fake_get(url, timeout=8.0):
        if "ticker" in url:
            return [1, 1, 1, 1, -5.0, -0.05, 95.0, 1, 1, 1]
        bars = []
        for i in range(30):
            close = 110.0 - i * 0.5
            bars.append([0, close, close, close, close, 1])
        return list(reversed(bars))

    monkeypatch.setattr(venues, "_get", fake_get)
    row = venues._bitfinex()
    assert row is not None
    assert row["price"] == 95.0
    assert row["change_pct"] is not None
    assert row["change_pct"] < 0
    assert len(row["spark"]) >= 2
    assert row["spark"] != [95.0, 95.0]


def test_bitfinex_without_hourly_bars_still_shows_down_day(monkeypatch):
    from agent1.market import venues

    def fake_get(url, timeout=8.0):
        if "ticker" in url:
            return [1, 1, 1, 1, -5.0, -0.05, 95.0, 1, 1, 1]
        raise OSError("no candles")

    monkeypatch.setattr(venues, "_get", fake_get)
    row = venues._bitfinex()
    assert row is not None
    assert row["spark"] == []
    assert row["change_pct"] == pytest.approx(-0.05)
    assert row["change_usd"] == pytest.approx(-5.0)


def test_ice_dxy_keeps_a_down_day(monkeypatch):
    import json
    from agent1.market import venues

    class FakeResp:
        def read(self):
            return json.dumps({"quotes": [{"last": 100.0, "change": -1.5}]}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(venues.urllib.request, "urlopen", lambda *a, **k: FakeResp())
    price, change_usd, chg, src = venues.ice_dxy()
    assert price == 100.0
    assert change_usd == -1.5
    assert chg == pytest.approx(-1.5 / 101.5)
    assert src == "ICE · DXY"

