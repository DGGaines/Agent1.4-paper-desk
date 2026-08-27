"""Desk strip contracts. Green math is not the screen."""

from pathlib import Path

from agent1.jail import view as jail_view
from agent1.status import desk_state, desk_to_json
from agent1.store.sqlite import Store
from agent1.types import (
    Bar,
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

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "agent1/static/desk.html").read_text(encoding="utf-8")
CSS = (ROOT / "agent1/static/desk.css").read_text(encoding="utf-8")
JS = (ROOT / "agent1/static/desk.js").read_text(encoding="utf-8")


def test_jail_copy_on_the_strip_is_kraken_not_honeypot():
    blob = HTML + JS
    assert "honeypot" not in blob.lower()
    assert "rug" not in blob.lower()
    assert "no Kraken sell" in HTML
    assert "no Kraken sell" in JS
    assert "paintJail" in JS
    assert "empty — five scans with no Kraken sell to lock" in JS


def test_last_sweep_sits_beside_sweepable_and_shows_zero_when_empty():
    assert HTML.index('id="t-sweep"') < HTML.index('id="t-last-swp"')
    assert "LAST SWEEP" in HTML
    assert 'id="t-last-swp"' in HTML
    assert "$0.00" in HTML.split('id="t-last-swp"', 1)[1][:80]
    assert '$("t-last-swp").textContent = lastSweepText(tr.last_sweep)' in JS
    assert 'return "$0.00"' in JS


def test_treasury_is_five_columns_on_the_strip():
    assert "grid-template-columns: repeat(5, minmax(0, 1fr))" in CSS
    for cell in ("t-alloc", "t-cash", "t-seats", "t-sweep", "t-last-swp"):
        assert f'id="{cell}"' in HTML


def test_banner_shows_next_rung_and_banked():
    assert "NEXT RUNG" in HTML
    assert "BANKED" in HTML
    assert 'id="t-rung"' in HTML
    assert HTML.index('id="t-last-dep"') < HTML.index('id="t-rung"')
    assert HTML.index('id="t-rung"') < HTML.index('id="t-banked"')
    assert "NOTEBOOK" in HTML
    assert 'id="equity-flag"' in HTML
    assert "sit_underwater" in JS
    assert "rung_progress" in JS


def test_paper_strip_says_no_queue():
    assert "NO QUEUE" in HTML
    assert "NO QUEUE" in JS


def test_desk_pnl_colors_use_the_same_tokens():
    assert "--up: #3dd68c" in CSS
    assert "--down: #ff5d6c" in CSS
    assert "--amber: #e8b86d" in CSS
    assert "var(--up)" in CSS
    assert "var(--down)" in CSS
    assert "#4ee89a" not in CSS
    assert "#ff7380" not in CSS
    assert "#c4b08a" not in CSS
    assert "var(--dim)" not in CSS
    assert ".watch-chg.up { color: var(--up); }" in CSS
    assert ".jail-kicker" in CSS
    assert 'id="live-open"' in HTML
    assert HTML.index('id="live-open"') < HTML.index('class="scan-flag"')
    assert "bindLiveGate" in JS
    assert "/api/live" not in JS
    assert "COSTS" in HTML
    assert "80 BPS IN" in HTML
    assert "80 BPS OUT" in HTML
    assert "IF-LIVE TAX ON WINS" in HTML
    assert "FEES 80 BPS EACH SIDE" in HTML
    # the panel must not invite a subtraction it does not do
    assert "GROSS BEFORE FEES" not in HTML
    assert "GROSS PRICE MOVE" in HTML
    assert "EXIT FEE" in HTML
    assert "grid.hidden = false" in JS
    assert 'tax.className = "cost-num"' in JS
    assert "law_line" in JS


def test_desk_does_not_label_a_90_minute_tape_as_seven_days():
    assert "LAST 7 DAYS" not in HTML
    assert "LAST SCANS" in HTML
    assert "THIS WEEK" not in HTML
    assert "THIS BOOK" in HTML
    assert "best[name] = { asset: name, chg: 0" not in JS
    assert "seenBase" in JS
    assert "change_pct || 0" not in JS


def test_served_desk_paints_jail_and_last_sweep(tmp_cfg, tmp_path):
    from http.client import HTTPConnection
    from http.server import ThreadingHTTPServer
    from threading import Thread

    from agent1.clock import utc_now
    from agent1.status import make_handler

    store = Store(tmp_path / "x.sqlite")

    def source():
        return desk_state(tmp_cfg, store, utc_now(), None, "trend", "")

    handler = make_handler(source, tmp_cfg)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    try:
        conn = HTTPConnection("127.0.0.1", port, timeout=3)
        conn.request("GET", "/", headers={"Host": f"127.0.0.1:{port}"})
        page = conn.getresponse().read().decode("utf-8")
        conn.close()
        assert "CRYPTO JAIL" in page
        assert "no Kraken sell" in page
        assert "LAST SWEEP" in page
        assert "honeypot" not in page.lower()
        assert "<button" not in page.lower()

        conn = HTTPConnection("127.0.0.1", port, timeout=3)
        conn.request("GET", "/api/state", headers={"Host": f"127.0.0.1:{port}"})
        import json

        payload = json.loads(conn.getresponse().read().decode("utf-8"))
        conn.close()
        assert payload["treasury"]["last_sweep"] == "—"
        assert "Kraken" in (payload.get("crypto_jail") or {}).get("note", "")
        assert payload["flatten_complete"] is True
        assert payload["flatten_equity"] == payload["cash"] or isinstance(payload["flatten_equity"], (int, float))
    finally:
        httpd.shutdown()


def test_incomplete_flatten_does_not_reuse_last_spark(tmp_cfg, tmp_path):
    """Old desk swapped in last spark when a seat had no mark. That looked healthier."""
    from datetime import datetime, timezone

    now = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)
    store = Store(tmp_path / "x.sqlite")
    pos = Position("ETH/USD", Side.BUY, 2.0, 100.0, now, 100.0, "donchian_breakout")
    store.write_tick(
        TickCommit(
            as_of=now,
            fills=(),
            positions=(pos,),
            decisions=(),
            candle_keys=(),
            scan=ScanTick(now, 0, 0, 0, 0, RegimeName.TREND, False, False, (), 0),
            day=DayState("2026-06-01", 5000, False, 0, False, 0.0),
            cash=1000.0,
            pair_locks=(),
            capital=CapitalState(CapitalMode.NORMAL, 4800.0, 5000, 0.96, "ok"),
            heartbeat_ts=now,
        )
    )
    snap = MarketSnapshot(
        marks={"BTC/USD": Mark("BTC/USD", 100000.0, ("kraken",), now)},
        books={"BTC/USD": Book("BTC/USD", "kraken", 99999.0, 100001.0, now)},
        funding=(),
        btc_4h_bars=(),
        bars={},
        bars_4h={},
        as_of=now,
    )
    state = desk_state(tmp_cfg, store, now, snap, "trend", "")
    assert state.flatten_complete is False
    assert state.omitted_marks == ("ETH/USD",)
    assert state.flatten_equity == 1000.0
    assert state.flatten_equity != 4800.0
    assert len(state.seats) == 1
    assert state.seats[0].mark is None
    payload = desk_to_json(state)
    assert payload["flatten_complete"] is False
    assert payload["seats"][0]["mark"] is None


def test_equity_spark_is_not_eaten_by_watch_tape(tmp_cfg, tmp_path):
    """Watch tape reused the name `spark` and wiped the equity chart."""
    from datetime import datetime, timezone

    now = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)
    store = Store(tmp_path / "x.sqlite")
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
            capital=CapitalState(CapitalMode.NORMAL, 4988.0, 5000, 0.9976, "ok"),
            heartbeat_ts=now,
        )
    )
    zzz = Bar(
        symbol="ZZZ/USD",
        timeframe="1d",
        open_time=now,
        close_time=now,
        open=1.0,
        high=1.0,
        low=1.0,
        close=1.0,
        volume=1.0,
        closed=True,
    )
    snap = MarketSnapshot(
        marks={
            "BTC/USD": Mark("BTC/USD", 100000.0, ("kraken",), now),
            "ZZZ/USD": Mark("ZZZ/USD", 1.0, ("kraken",), now),
        },
        books={"BTC/USD": Book("BTC/USD", "kraken", 99999.0, 100001.0, now)},
        funding=(),
        btc_4h_bars=(),
        bars={"ZZZ/USD": (zzz,)},
        bars_4h={},
        as_of=now,
    )
    state = desk_state(tmp_cfg, store, now, snap, "trend", "")
    assert state.equity_spark == (4988.0,)
    payload = desk_to_json(state)
    assert payload["equity_spark"] == [4988.0]
    assert payload["equity_spark"] != [1.0]


def test_jail_view_note_matches_strip(tmp_cfg):
    shown = jail_view(tmp_cfg)
    assert "Kraken" in shown["note"]
    assert "honeypot" not in shown["note"].lower()


def test_ticker_does_not_paint_inmates():
    assert "function isJailed" in JS
    assert "if (isJailed(s, d.symbol)) return;" in JS
    assert "seenBase[tickerBase(w.symbol)] || isJailed(s, w.symbol)" in JS


def test_coin_pit_is_core_plus_scan_pumps():
    assert 'PIT_CORE = ["BTC", "ETH", "XRP", "XLM", "HBAR"]' in JS
    assert "PIT_PUMPS = 6" in JS
    assert "syncPit(s)" in JS
    assert "syncPit(s.ledger)" not in JS
    assert "s.cube_tape" in JS
    assert "function printOf(" in JS
    assert "if (best[key]) return;" in JS
    assert "isJailed(s, key)" in JS
    assert "chg > prev.chg" not in JS


def test_coin_pit_uses_packed_colored_bubbles():
    assert "bagPit.foam = true" in JS
    assert "function stepBilliard" in JS
    assert "function stepFoam" not in JS
    assert "function drawBubble" in JS
    assert "function pitPct" in JS
    assert "toFixed(Math.abs(n) >= 0.1" not in JS
    assert "PIT_SPD = 12" in JS
    assert "createRadialGradient" in JS
    assert 'shown === "+0.00%"' in JS
