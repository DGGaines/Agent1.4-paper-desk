"""Broker protocol. Paper fills. Live stays locked until every gate is open."""

from __future__ import annotations

from agent1.broker.live import LiveBroker
from agent1.broker.paper import PaperBroker
from agent1.config import Config
from agent1.errors import LiveTradingDisabled


def build_broker(cfg: Config, cash: float | None = None, *, venue=None):
    """Clock talks to this. Paper is the default. Live only when gates are open."""
    if cfg.mode == "paper":
        return PaperBroker(cfg, cash=cash)
    if not cfg.live_gates_open():
        raise LiveTradingDisabled("live gates closed — refusing to construct a live broker")
    if venue is None:
        from agent1.exchange.kraken_spot import CcxtKrakenSpot
        import os

        venue = CcxtKrakenSpot(
            os.environ.get("KRAKEN_API_KEY", ""),
            os.environ.get("KRAKEN_API_SECRET", ""),
        )
    return LiveBroker(cfg, venue=venue, cash=cash)
