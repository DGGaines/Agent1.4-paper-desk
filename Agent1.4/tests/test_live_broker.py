from datetime import datetime, timezone
from pathlib import Path

import pytest

from agent1.broker.live import LiveBroker
from agent1.config import load_config
from agent1.errors import ConfigError, LiveTradingDisabled
from agent1.types import Mark, OrderIntent, Side


def test_unarmed_live_broker_refuses_execute():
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


def test_brokers_have_no_split_send_apply():
    from agent1.broker.base import Broker
    from agent1.broker.paper import PaperBroker

    for cls in (LiveBroker, PaperBroker):
        assert not hasattr(cls, "send")
        assert not hasattr(cls, "apply_fill")
    assert "send" not in getattr(Broker, "__annotations__", {})
    assert not hasattr(Broker, "send")
    assert not hasattr(Broker, "apply_fill")


def _paper_env(tmp_path, extra=None):
    env = {
        "MODE": "paper",
        "ALLOW_LIVE": "false",
        "AGENT1_DATA_DIR": str(tmp_path / "data"),
        "AGENT1_INSTANCE": "test",
    }
    if extra:
        env.update(extra)
    return env


def test_load_config_refuses_live_mode(tmp_path):
    root = Path(__file__).resolve().parent.parent
    with pytest.raises(ConfigError, match="refuses live mode"):
        load_config(root / "config.paper.yaml", env=_paper_env(tmp_path, {"MODE": "live"}))


def test_load_config_refuses_kraken_key(tmp_path):
    root = Path(__file__).resolve().parent.parent
    with pytest.raises(ConfigError, match="refuses Kraken API keys"):
        load_config(root / "config.paper.yaml", env=_paper_env(tmp_path, {"KRAKEN_API_KEY": "x"}))


def test_load_config_refuses_kraken_secret(tmp_path):
    root = Path(__file__).resolve().parent.parent
    with pytest.raises(ConfigError, match="refuses Kraken API keys"):
        load_config(root / "config.paper.yaml", env=_paper_env(tmp_path, {"KRAKEN_API_SECRET": "x"}))


def test_paper_live_gates_stay_closed(tmp_cfg):
    assert tmp_cfg.live_gates_open({"ALLOW_LIVE": "true", "MODE": "paper"}) is False
    assert tmp_cfg.mode == "paper"
    assert tmp_cfg.live.enabled is False
    assert tmp_cfg.live.confirm_live is False


def test_ccxt_feed_has_empty_credentials(tmp_cfg):
    from agent1.market.feed import CcxtFeed

    feed = CcxtFeed(tmp_cfg)
    assert feed._ex, "expected public venue clients"
    for name, ex in feed._ex.items():
        assert not getattr(ex, "apiKey", ""), name
        assert not getattr(ex, "secret", ""), name
