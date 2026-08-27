"""Typed failures. Callers catch these; never a bare Exception swallow."""


class AgentError(Exception):
    """Base for every agent-raised error."""


class ConfigError(AgentError):
    """YAML missing, env contradiction, or live requested with a closed gate."""


class VenueIOError(AgentError):
    """A public venue timed out, rejected, or returned unusable data."""

    def __init__(self, venue: str, message: str) -> None:
        self.venue = venue
        super().__init__(f"{venue}: {message}")


class LiveTradingDisabled(AgentError):
    """Live path is locked. Gates closed, or LiveBroker constructed unarmed."""


class OrderUnfilled(AgentError):
    """Venue did not fill. Seat and cash must be unchanged."""

    def __init__(self, symbol: str, side: str, detail: str) -> None:
        self.symbol = symbol
        super().__init__(f"{side} {symbol} unfilled: {detail}")


class MarksIncomplete(AgentError):
    """A seated position has no mark; flatten-now omitted it."""

    def __init__(self, omitted: tuple[str, ...]) -> None:
        self.omitted = omitted
        super().__init__(f"marks omitted for seated symbols: {omitted}")


class JailUnreadable(AgentError):
    """The jail file exists and will not parse. Unknown inmates, not none."""

    def __init__(self, path: str) -> None:
        self.path = path
        super().__init__(f"crypto jail unreadable: {path}")


class LockHeld(AgentError):
    """Another agent process already holds the exclusive lock."""


class PersistError(AgentError):
    """SQLite refused a write. Journal must not run after this."""


class TreasuryError(AgentError):
    """Ledger refused a deposit, sweep, or unfund."""


class KrakenBalanceUnavailable(AgentError):
    """This paper book does not fetch Kraken balances over the network."""


class InsufficientCash(AgentError):
    """Buy notional+fee exceeds cash. Refuse; do not go negative."""

    def __init__(self, need: float, have: float) -> None:
        self.need = need
        self.have = have
        super().__init__(f"notional+fee ${need:.4f} exceeds cash ${have:.4f}")


class NoSeat(AgentError):
    """SELL of a symbol with no seated position. Never invent free money."""

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol
        super().__init__(f"SELL {symbol} with no seat")
