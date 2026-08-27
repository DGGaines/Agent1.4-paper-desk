import json
from datetime import datetime, timezone
from pathlib import Path

from agent1.status import _local_host_header, _peer_loopback


def test_uptime_does_not_claim_live_on_a_stale_pulse(tmp_cfg):
    """A pid that does not match the boot record is not a reason to say LIVE."""
    from agent1.heartbeat import stamp_heartbeat
    from agent1.uptime import stamp_boot, uptime_path, view

    now = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)
    tmp_cfg.data_dir.mkdir(parents=True, exist_ok=True)
    stamp_boot(tmp_cfg, now)
    stamp_heartbeat(tmp_cfg.heartbeat_path(), now)
    path = uptime_path(tmp_cfg)
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["pid"] = 1
    path.write_text(json.dumps(raw), encoding="utf-8")

    got = view(tmp_cfg, now, heartbeat_age_s=9999.0, stale=True)
    assert got.live is False
    assert got.down_s == 9999.0
    assert view(tmp_cfg, now, heartbeat_age_s=1.0, stale=False).live is True


def test_only_loopback_peers_accepted():
    assert _peer_loopback("127.0.0.1")
    assert _peer_loopback("::1")
    assert _peer_loopback("::ffff:127.0.0.1")
    assert not _peer_loopback("8.8.8.8")
    assert not _peer_loopback("0.0.0.0")


def test_desk_rejects_foreign_host_header():
    assert _local_host_header("127.0.0.1")
    assert _local_host_header("127.0.0.1:8787")
    assert _local_host_header("localhost:8787")
    assert not _local_host_header("evil.example")
    assert not _local_host_header("")


def test_desk_html_has_no_trade_controls():
    html = Path(__file__).resolve().parent.parent.joinpath("agent1/static/desk.html").read_text(encoding="utf-8")
    css = Path(__file__).resolve().parent.parent.joinpath("agent1/static/desk.css").read_text(encoding="utf-8")
    js = Path(__file__).resolve().parent.parent.joinpath("agent1/static/desk.js").read_text(encoding="utf-8")
    blob = html + css + js
    assert "<button" not in blob.lower()
    assert "enable live" not in blob.lower()
    assert "type=\"submit\"" not in blob.lower()
    assert 'id="live-open"' in html
    assert html.index('id="live-open"') < html.index('class="scan-flag"')
    assert "/api/live" not in blob
    assert "I UNDERSTAND THIS SPENDS REAL MONEY" in js
    assert "This paper book still cannot go live" in js
    assert 'id="live-key"' not in html
    assert 'id="live-secret"' not in html
    assert 'id="live-perms"' not in html
    assert "Kraken key" not in html
    assert 'type="password"' not in html
    assert "gaps.push(\"Kraken key\")" not in js
    # label exists; it is not a control
    assert "FLATTEN NOW" in html
    assert "CRYPTO JAIL" in html
    assert html.index('id="t-sweep"') < html.index('id="t-last-swp"')
    assert html.index('id="t-banner"') < html.index('id="t-reserve"')
    assert html.index('id="t-reserve"') < html.index('id="t-last-dep"')
    assert "role=\"button\"" not in blob.lower()
    assert "onclick" not in blob.lower()


def test_status_rejects_post(tmp_cfg, tmp_path):
    from http.client import HTTPConnection
    from threading import Event
    import time

    from agent1.status import desk_state, make_handler, start_status_thread
    from agent1.store.sqlite import Store
    from agent1.clock import utc_now

    store = Store(tmp_path / "x.sqlite")

    def source():
        return desk_state(tmp_cfg, store, utc_now(), None, "trend", "")

    # bind an ephemeral port
    cfg = tmp_cfg
    from http.server import ThreadingHTTPServer
    handler = make_handler(source, cfg)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    import threading
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        conn = HTTPConnection("127.0.0.1", port, timeout=3)
        conn.request("POST", "/api/state")
        resp = conn.getresponse()
        assert resp.status == 405
        conn.close()
        conn = HTTPConnection("127.0.0.1", port, timeout=3)
        conn.request("GET", "/api/state", headers={"Host": "evil.example"})
        resp = conn.getresponse()
        assert resp.status == 403
        assert b"localhost host" in resp.read()
        conn.close()
        conn = HTTPConnection("127.0.0.1", port, timeout=3)
        conn.request("GET", "/", headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        assert resp.status == 200
        body = resp.read().decode("utf-8")
        assert "AGENT 1" in body
        assert "<button" not in body.lower()
        assert "TREASURY" in body
        assert "COSTS" in body
        conn.close()
        conn = HTTPConnection("127.0.0.1", port, timeout=3)
        conn.request("GET", "/api/state", headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        assert resp.status == 200
        import json
        payload = json.loads(resp.read().decode("utf-8"))
        assert "treasury" in payload
        assert "sweepable" in payload["treasury"]
        assert "costs" in payload
        assert "fees_usd" in payload["costs"]["today"]
        assert "x_money" in payload
        conn.close()
    finally:
        httpd.shutdown()



def test_seat_pnl_uses_fillable_sell_not_mid(tmp_cfg, tmp_path):
    """OLD: pnl = (mid - entry) / entry. Mid 110 / entry 100 is green; bid 99 is not.

    Mid stays the quote column. Seat pnl_pct must not call the seat green on mid.
    """
    from datetime import datetime, timezone

    import agent1.status as st
    from agent1.status import desk_state
    from agent1.store.sqlite import Store
    from agent1.types import (
        Book,
        CapitalMode,
        CapitalState,
        DayState,
        Mark,
        MarketSnapshot,
        Position,
        RegimeName,
        ScanTick,
        Side,
        TickCommit,
    )

    now = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)
    store = Store(tmp_path / "x.sqlite")
    pos = Position("ETH/USD", Side.BUY, 1.0, 100.0, now, 100.0, "sma_trend",
    )
    store.write_tick(
        TickCommit(
            as_of=now,
            fills=(),
            positions=(pos,),
            decisions=(),
            candle_keys=(),
            scan=ScanTick(now, 0, 0, 0, 0, RegimeName.TREND, False, False, (), 0),
            day=DayState("2026-06-01", 5000, False, 0, False, 0.0),
            cash=5000.0,
            pair_locks=(),
            capital=CapitalState(CapitalMode.NORMAL, 5000.0, 5000, 1.0, "ok"),
            heartbeat_ts=now,
        )
    )
    mark = Mark("ETH/USD", 110.0, ("kraken", "coinbase"), now)
    book = Book("ETH/USD", "kraken", bid=99.0, ask=121.0, ts=now)
    snap = MarketSnapshot(
        marks={"ETH/USD": mark},
        books={"ETH/USD": book},
        funding=(),
        btc_4h_bars=(),
        bars={},
        bars_4h={},
        as_of=now,
    )
    with st._cube_lock:
        prev_rows = dict(st._cube_cache["rows"])
        prev_ts = st._cube_cache["ts"]
        prev_busy = st._cube_cache["busy"]
        st._cube_cache["rows"] = {}
        st._cube_cache["ts"] = 0.0
        st._cube_cache["busy"] = True
    try:
        state = desk_state(tmp_cfg, store, now, snap, "trend", "")
        assert len(state.seats) == 1
        # OLD: seats_open = len(seats), so one filled seat read "1 OPEN" and an
        # empty book read "0 OPEN". The footer said the exact opposite of truth.
        assert state.seats_open == tmp_cfg.account.seats - 1
        assert state.seats_total == tmp_cfg.account.seats
        # The floor must reach the desk, or a stopped book looks like a quiet one.
        assert state.deep_stop_floor == 5000.0 * (1 - tmp_cfg.risk.deep_stop_pct)
        seat = state.seats[0]
        assert seat.mark is None
        assert abs(seat.pnl_pct - ((99.0 - 100.0) / 100.0)) < 1e-12
        assert seat.pnl_pct < 0
        mid_pnl = (110.0 - 100.0) / 100.0
        assert mid_pnl > 0
        assert seat.pnl_pct != mid_pnl
    finally:
        with st._cube_lock:
            st._cube_cache["rows"] = prev_rows
            st._cube_cache["ts"] = prev_ts
            st._cube_cache["busy"] = prev_busy



def test_status_reader_has_no_gecko():
    src = Path(__file__).resolve().parent.parent.joinpath("agent1/status.py").read_text(encoding="utf-8")
    assert "gecko_quotes" not in src
    assert "merge_quotes" not in src
    assert "from agent1.ledger import ensure_profile as ensure_ledger, view as ledger_view" in src
    assert "len(spark) >= 96" in src
    assert "def _cube_print(" in src
    assert "snapshot and ()" not in src
    assert "tape_btc" not in src
    assert 'trow.get("btc")' not in src
    assert "def _chg(" not in src
    assert "[open_px or price, price]" not in src


def test_desk_js_is_a_reader():
    js = Path(__file__).resolve().parent.parent.joinpath("agent1/static/desk.js").read_text(encoding="utf-8")
    html = Path(__file__).resolve().parent.parent.joinpath("agent1/static/desk.html").read_text(encoding="utf-8")
    assert "tickerMap" not in js
    assert "function cubeOf(" in js
    assert "function printOf(" in js
    assert "gecko" not in js.lower()
    assert "PIT_SPD = 12" in js
    assert "86400" not in js
    assert "AGENT 1.4" in html
    assert "desk.js?v=" in html
    assert 'UD_KEY = "agent1.ud"' in js
    assert "lastScanSeen === null" in js


def test_cube_tape_latches_live_then_stale_then_down():
    import time

    from agent1 import status as st

    now = time.time()
    row = {
        "name": "BTC",
        "price": 70000.0,
        "change_pct": 0.01,
        "change_usd": 700.0,
        "spark": [69000.0] * 96,
        "source": "Kraken · XXBTZUSD · 24h",
        "feed": "kraken",
        "alive": True,
        "as_of_unix": now,
        "feed_status": "live",
    }
    with st._cube_lock:
        prev_rows = dict(st._cube_cache["rows"])
        prev_ts = st._cube_cache["ts"]
        prev_busy = st._cube_cache["busy"]
        st._cube_cache["rows"] = {"BTC": dict(row)}
        st._cube_cache["ts"] = now - 10
        st._cube_cache["busy"] = True
    try:
        tape = st.cube_tape()
        assert tape["BTC"]["feed_status"] == "live"
        assert tape["BTC"]["price"] == 70000.0
        with st._cube_lock:
            st._cube_cache["ts"] = now - 100
            st._cube_cache["busy"] = True
        tape = st.cube_tape()
        assert tape["BTC"]["feed_status"] == "stale"
        assert tape["BTC"]["price"] == 70000.0
        with st._cube_lock:
            st._cube_cache["ts"] = now - 400
            st._cube_cache["busy"] = True
        tape = st.cube_tape()
        assert tape["BTC"]["feed_status"] == "down"
        assert tape["BTC"]["price"] == 70000.0
    finally:
        with st._cube_lock:
            st._cube_cache["rows"] = prev_rows
            st._cube_cache["ts"] = prev_ts
            st._cube_cache["busy"] = prev_busy


def test_cube_refresh_malformed_json_clears_busy_and_allows_next_kick(monkeypatch):
    import io

    from agent1 import status as st

    class FakeResp:
        def __enter__(self):
            return io.BytesIO(b"{not-json")

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(st.urllib.request, "urlopen", lambda *a, **k: FakeResp())
    kicked = {"n": 0}

    def wrap(lock, cache, target, name):
        kicked["n"] += 1

    with st._cube_lock:
        prev_rows = dict(st._cube_cache["rows"])
        prev_ts = st._cube_cache["ts"]
        prev_busy = st._cube_cache["busy"]
        st._cube_cache["busy"] = True
        st._cube_cache["ts"] = 0.0
    try:
        st._cube_refresh()
        with st._cube_lock:
            assert st._cube_cache["busy"] is False
        monkeypatch.setattr(st, "_kick", wrap)
        st.cube_tape()
        assert kicked["n"] == 1
    finally:
        with st._cube_lock:
            st._cube_cache["rows"] = prev_rows
            st._cube_cache["ts"] = prev_ts
            st._cube_cache["busy"] = prev_busy


def test_watch_24h_follows_kraken_cube_not_daily_bars(tmp_cfg, tmp_path):
    """BTC under equity was yesterday's daily close. Tape is Kraken 15m 24h."""
    import time
    from datetime import datetime, timezone

    import pytest

    import agent1.status as st
    from agent1.status import desk_state
    from agent1.store.sqlite import Store
    from agent1.types import (
        Bar,
        CapitalMode,
        CapitalState,
        DayState,
        Mark,
        MarketSnapshot,
        RegimeName,
        ScanTick,
        TickCommit,
    )

    now = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)
    store = Store(tmp_path / "w.sqlite")
    store.write_tick(
        TickCommit(
            as_of=now,
            fills=(),
            positions=(),
            decisions=(),
            candle_keys=(),
            scan=ScanTick(now, 0, 0, 0, 0, RegimeName.TREND, False, False, (), 0),
            day=DayState("2026-06-01", 5000, False, 0, False, 0.0),
            cash=5000.0,
            pair_locks=(),
            capital=CapitalState(CapitalMode.NORMAL, 5000.0, 5000, 1.0, "ok"),
            heartbeat_ts=now,
        )
    )
    prev = Bar(
        symbol="BTC/USD",
        timeframe="1d",
        open_time=now,
        close_time=now,
        open=100000.0,
        high=100000.0,
        low=100000.0,
        close=100000.0,
        volume=1.0,
        closed=True,
    )
    last = Bar(
        symbol="BTC/USD",
        timeframe="1d",
        open_time=now,
        close_time=now,
        open=50000.0,
        high=50000.0,
        low=50000.0,
        close=50000.0,
        volume=1.0,
        closed=True,
    )
    snap = MarketSnapshot(
        marks={"BTC/USD": Mark("BTC/USD", 50000.0, ("kraken",), now)},
        books={},
        funding=(),
        btc_4h_bars=(),
        bars={"BTC/USD": (prev, last)},
        bars_4h={},
        as_of=now,
    )
    row = {
        "name": "BTC",
        "price": 78900.0,
        "change_pct": 0.0014,
        "change_usd": 110.0,
        "spark": [78000.0] * 90 + [78900.0] * 6,
        "source": "Kraken · XXBTZUSD · 24h",
        "feed": "kraken",
        "alive": True,
        "as_of_unix": time.time(),
        "feed_status": "live",
    }
    with st._cube_lock:
        prev_rows = dict(st._cube_cache["rows"])
        prev_ts = st._cube_cache["ts"]
        prev_busy = st._cube_cache["busy"]
        st._cube_cache["rows"] = {"BTC": dict(row)}
        st._cube_cache["ts"] = time.time()
        st._cube_cache["busy"] = False
    try:
        state = desk_state(tmp_cfg, store, now, snap, "trend", "")
        watch = next(w for w in state.watches if w.symbol.startswith("BTC"))
        assert watch.change_pct == pytest.approx(0.0014)
        assert watch.change_pct != pytest.approx(-0.5)
        assert watch.mid == pytest.approx(78900.0)
        tick = next(t for t in state.tickers if t.symbol.startswith("BTC"))
        assert tick.change_pct == pytest.approx(0.0014)
        assert tick.mid == pytest.approx(78900.0)
        eth = next(w for w in state.watches if w.symbol.startswith("ETH"))
        assert eth.mid is None
        assert eth.change_pct is None
    finally:
        with st._cube_lock:
            st._cube_cache["rows"] = prev_rows
            st._cube_cache["ts"] = prev_ts
            st._cube_cache["busy"] = prev_busy


def test_reader_does_not_invent_a_second_clock_when_cube_is_empty(tmp_cfg, tmp_path):
    """Daily bars and ccxt mid must not paint last or 24h. Blank until Kraken cube lands."""
    from datetime import datetime, timezone

    import agent1.status as st
    from agent1.status import desk_state
    from agent1.store.sqlite import Store
    from agent1.types import (
        Bar,
        CapitalMode,
        CapitalState,
        DayState,
        Mark,
        MarketSnapshot,
        Position,
        RegimeName,
        ScanTick,
        Side,
        TickCommit,
    )

    now = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)
    store = Store(tmp_path / "empty-cube.sqlite")
    pos = Position("ETH/USD", Side.BUY, 1.0, 100.0, now, 100.0, "sma_trend")
    store.write_tick(
        TickCommit(
            as_of=now,
            fills=(),
            positions=(pos,),
            decisions=(),
            candle_keys=(),
            scan=ScanTick(now, 0, 0, 0, 0, RegimeName.TREND, False, False, (), 0),
            day=DayState("2026-06-01", 5000, False, 0, False, 0.0),
            cash=5000.0,
            pair_locks=(),
            capital=CapitalState(CapitalMode.NORMAL, 5000.0, 5000, 1.0, "ok"),
            heartbeat_ts=now,
        )
    )
    prev = Bar(
        symbol="BTC/USD",
        timeframe="1d",
        open_time=now,
        close_time=now,
        open=100000.0,
        high=100000.0,
        low=100000.0,
        close=100000.0,
        volume=1.0,
        closed=True,
    )
    last = Bar(
        symbol="BTC/USD",
        timeframe="1d",
        open_time=now,
        close_time=now,
        open=50000.0,
        high=50000.0,
        low=50000.0,
        close=50000.0,
        volume=1.0,
        closed=True,
    )
    snap = MarketSnapshot(
        marks={
            "BTC/USD": Mark("BTC/USD", 50000.0, ("kraken",), now),
            "BTC/USDT": Mark("BTC/USDT", 50100.0, ("kraken",), now),
            "ETH/USD": Mark("ETH/USD", 110.0, ("kraken",), now),
        },
        books={},
        funding=(),
        btc_4h_bars=(),
        bars={"BTC/USD": (prev, last)},
        bars_4h={},
        as_of=now,
    )
    with st._cube_lock:
        prev_rows = dict(st._cube_cache["rows"])
        prev_ts = st._cube_cache["ts"]
        prev_busy = st._cube_cache["busy"]
        st._cube_cache["rows"] = {}
        st._cube_cache["ts"] = 0.0
        st._cube_cache["busy"] = True
    try:
        state = desk_state(tmp_cfg, store, now, snap, "trend", "")
        watch = next(w for w in state.watches if w.symbol.startswith("BTC"))
        assert watch.mid is None
        assert watch.change_pct is None
        assert watch.spark == ()
        btc_ticks = [t for t in state.tickers if t.symbol.startswith("BTC")]
        assert len(btc_ticks) == 1
        assert btc_ticks[0].mid is None
        assert btc_ticks[0].change_pct is None
        seat = state.seats[0]
        assert seat.mark is None
        assert seat.change_pct is None
    finally:
        with st._cube_lock:
            st._cube_cache["rows"] = prev_rows
            st._cube_cache["ts"] = prev_ts
            st._cube_cache["busy"] = prev_busy
