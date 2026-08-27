"""Kraken account surface. Balances only. Withdraw/transfer/create_order do not exist."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Mapping, Protocol

from agent1.errors import ConfigError, KrakenBalanceUnavailable


@dataclass(frozen=True)
class SpotBalance:
    asset: str
    free: float


@dataclass(frozen=True)
class SpotBalances:
    balances: tuple[SpotBalance, ...]
    as_of: datetime


@dataclass(frozen=True)
class KrakenKeyPolicy:
    """The only key type that will ever be accepted later: query + trade, no withdraw."""

    allow_withdraw: bool = False


def assert_trade_only_keys(permissions: str, policy: KrakenKeyPolicy) -> None:
    if policy.allow_withdraw:
        raise ConfigError("allow_withdraw must be false — the agent never withdraws")
    lowered = permissions.lower()
    if "withdraw" in lowered or "transfer" in lowered:
        raise ConfigError(
            "withdraw-permission keys are rejected. Use a query+trade key only."
        )


class KrakenAccount(Protocol):
    def fetch_spot_balances(self) -> SpotBalances: ...


class UnavailableKrakenAccount:
    """This paper book never hits the network for balances. Keys are not enough."""

    def fetch_spot_balances(self) -> SpotBalances:
        raise KrakenBalanceUnavailable(
            "this paper book does not fetch Kraken balances over the network"
        )


class FakeKrakenAccount:
    """Tests only. Never used to move money."""

    def __init__(self, balances: Mapping[str, float], as_of: datetime | None = None) -> None:
        self._balances = dict(balances)
        self._as_of = as_of or datetime.now(timezone.utc)

    def fetch_spot_balances(self) -> SpotBalances:
        rows = tuple(SpotBalance(asset=k, free=float(v)) for k, v in sorted(self._balances.items()))
        return SpotBalances(balances=rows, as_of=self._as_of)
