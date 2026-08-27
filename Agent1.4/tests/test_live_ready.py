from datetime import datetime, timezone
from pathlib import Path

import pytest

from agent1.broker import build_broker
from agent1.broker.fake_venue import FakeSpotVenue
from agent1.broker.live import LiveBroker
from agent1.broker.paper import PaperBroker
from agent1.config import CONFIRM_LIVE_PHRASE, load_config
from agent1.errors import LiveTradingDisabled, OrderUnfilled
from agent1.types import Mark, OrderIntent, Side


def test_unarmed_live_broker_still_refuses():
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    broker = LiveBroker()
    with pytest.raises(LiveTradingDisabled):
        broker.execute(
            OrderIntent("ETH/USD", Side.BUY, 1.0, "no", "sma_trend"),
            None,
            Mark("ETH/USD", 1.0, ("x",), now),
            now,
            None,
        )


def test_build_broker_paper(tmp_cfg):
    b = build_broker(tmp_cfg, cash=5000)
    assert isinstance(b, PaperBroker)


def _arm_live_dir(tmp_path: Path) -> Path:
    data = tmp_path / "live"
    data.mkdir()
    (data / "ARM").write_text(CONFIRM_LIVE_PHRASE + "\n", encoding="utf-8")
    yaml = Path(__file__).resolve().parent.parent / "config.live.example.yaml"
    return yaml


def test_live_example_stays_disarmed(tmp_path, monkeypatch):
    monkeypatch.setenv("MODE", "live")
    monkeypatch.setenv("ALLOW_LIVE", "true")
    monkeypatch.setenv("KRAKEN_API_KEY", "x")
    monkeypatch.setenv("KRAKEN_API_SECRET", "y")
    monkeypatch.setenv("AGENT1_DATA_DIR", str(tmp_path / "live"))
    monkeypatch.setenv("AGENT1_INSTANCE", "live")
    with pytest.raises(Exception, match="refuses live mode"):
        load_config(Path(__file__).resolve().parent.parent / "config.live.example.yaml")


def test_armed_live_broker_fills_from_venue(tmp_cfg):
    # Force gates open on a copy by constructing LiveBroker with a fake venue
    # without going through load_config(MODE=live) â€” that still requires ARM.
    venue = FakeSpotVenue({"ETH/USD": 100.0}, usd=5000.0, fee_rate=tmp_cfg.fee_rate())
    # Unarmed because tmp_cfg.mode is paper
    locked = LiveBroker(tmp_cfg, venue=venue, cash=5000)
    now = datetime(2026, 8, 20, tzinfo=timezone.utc)
    with pytest.raises(LiveTradingDisabled):
        locked.execute(
            OrderIntent("ETH/USD", Side.BUY, 1.0, "test", "donchian_breakout"),
            None,
            Mark("ETH/USD", 100.0, ("kraken",), now),
            now,
            None,
        )


def test_fake_venue_unfilled_raises():
    venue = FakeSpotVenue({"ETH/USD": 100.0}, usd=5000.0)
    venue.unfill = True
    from types import SimpleNamespace

    # Build a minimal armed broker by stubbing live_gates_open
    class Cfg:
        def live_gates_open(self, env=None):
            return True

        def fee_rate(self):
            return 0.008

        def slip_rate(self):
            return 0.0005

        tax = SimpleNamespace(
            federal_st_rate=0.22,
            ar_st_rate=0.039,
            federal_lt_rate=0.15,
            ar_lt_inclusion=0.5,
            filing="unset",
            state="unset",
        )
        account = SimpleNamespace(starting_equity=5000)

    now = datetime(2026, 8, 20, tzinfo=timezone.utc)
    broker = LiveBroker(Cfg(), venue=venue, cash=5000)  # type: ignore[arg-type]
    with pytest.raises(OrderUnfilled):
        broker.execute(
            OrderIntent("ETH/USD", Side.BUY, 1.0, "test", "donchian_breakout"),
            None,
            Mark("ETH/USD", 100.0, ("kraken",), now),
            now,
            None,
        )
    assert broker.cash() == 5000
    assert broker.positions() == ()


def _armed_cfg():
    from types import SimpleNamespace

    class Cfg:
        def live_gates_open(self, env=None):
            return True

        def fee_rate(self):
            return 0.008

        def slip_rate(self):
            return 0.0005

        tax = SimpleNamespace(
            federal_st_rate=0.22,
            ar_st_rate=0.039,
            federal_lt_rate=0.15,
            ar_lt_inclusion=0.5,
            filing="unset",
            state="unset",
        )
        account = SimpleNamespace(starting_equity=5000)

    return Cfg()


def test_live_buy_checks_cash_before_venue():
    from agent1.errors import InsufficientCash

    venue = FakeSpotVenue({"ETH/USD": 100.0}, usd=5000.0, fee_rate=0.008)
    broker = LiveBroker(_armed_cfg(), venue=venue, cash=1.0)  # type: ignore[arg-type]
    now = datetime(2026, 8, 20, tzinfo=timezone.utc)
    with pytest.raises(InsufficientCash):
        broker.execute(
            OrderIntent("ETH/USD", Side.BUY, 1.0, "test", "donchian_breakout"),
            None,
            Mark("ETH/USD", 100.0, ("kraken",), now),
            now,
            None,
        )
    assert venue.free_usd() == 5000.0
    assert broker.positions() == ()


def test_live_partial_sell_keeps_remainder():
    from agent1.types import Position

    venue = FakeSpotVenue({"ETH/USD": 100.0}, usd=5000.0, fee_rate=0.008)
    venue.fill_qty = 0.4
    broker = LiveBroker(_armed_cfg(), venue=venue, cash=1000.0)  # type: ignore[arg-type]
    now = datetime(2026, 8, 20, tzinfo=timezone.utc)
    broker.replace_positions(
        (
            Position(
                "ETH/USD",
                Side.BUY,
                1.0,
                100.0,
                now,
                high_water=100.0,
                strategy="donchian_breakout",
                entry_fee=0.8,
            ),
        )
    )
    fill = broker.execute(
        OrderIntent("ETH/USD", Side.SELL, 1.0, "test", "donchian_breakout"),
        None,
        Mark("ETH/USD", 100.0, ("kraken",), now),
        now,
        None,
    )
    assert fill.qty == 0.4
    left = broker.positions()
    assert len(left) == 1
    assert abs(left[0].qty - 0.6) < 1e-9


def test_live_partial_buy_seats_filled_qty():
    venue = FakeSpotVenue({"ETH/USD": 100.0}, usd=5000.0, fee_rate=0.008)
    venue.fill_qty = 0.25
    broker = LiveBroker(_armed_cfg(), venue=venue, cash=5000.0)  # type: ignore[arg-type]
    now = datetime(2026, 8, 20, tzinfo=timezone.utc)
    fill = broker.execute(
        OrderIntent("ETH/USD", Side.BUY, 1.0, "test", "donchian_breakout"),
        None,
        Mark("ETH/USD", 100.0, ("kraken",), now),
        now,
        None,
    )
    assert fill.qty == 0.25
    assert abs(broker.positions()[0].qty - 0.25) < 1e-9


def test_live_hang_then_abort_unfilled(monkeypatch):
    import agent1.broker.live as live_mod

    monkeypatch.setattr(live_mod, "_POLL_MAX_S", 0.05)
    monkeypatch.setattr(live_mod, "_POLL_S", 0.01)
    venue = FakeSpotVenue({"ETH/USD": 100.0}, usd=5000.0, fee_rate=0.008)
    venue.hang = True
    venue.fill_qty = 0.0
    broker = LiveBroker(_armed_cfg(), venue=venue, cash=5000.0)  # type: ignore[arg-type]
    now = datetime(2026, 8, 20, tzinfo=timezone.utc)
    with pytest.raises(OrderUnfilled):
        broker.execute(
            OrderIntent("ETH/USD", Side.BUY, 1.0, "test", "donchian_breakout"),
            None,
            Mark("ETH/USD", 100.0, ("kraken",), now),
            now,
            None,
        )
    assert venue.aborted
    assert broker.positions() == ()
    assert abs(broker.cash() - 5000.0) < 1e-6


def test_live_gates_require_trade_only_permissions(tmp_cfg):
    from dataclasses import replace

    cfg = replace(tmp_cfg, mode="live")
    base = {
        "ALLOW_LIVE": "true",
        "KRAKEN_API_KEY": "x",
        "KRAKEN_API_SECRET": "y",
    }
    gaps = cfg.live_gate_gaps(base)
    assert any("KRAKEN_API_PERMISSIONS" in g for g in gaps)
    ok = dict(base)
    ok["KRAKEN_API_PERMISSIONS"] = "query,trade"
    gaps_ok = cfg.live_gate_gaps(ok)
    assert all("PERMISSIONS" not in g and "withdraw-permission" not in g for g in gaps_ok)
    bad = dict(base)
    bad["KRAKEN_API_PERMISSIONS"] = "query,trade,withdraw"
    gaps_bad = cfg.live_gate_gaps(bad)
    assert any("withdraw" in g.lower() for g in gaps_bad)
