"""If-live tax estimate. Paper fills are not taxable. This is not a 1040."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from agent1.config import Config, TaxCfg
from agent1.errors import ConfigError
from agent1.money import round_tax


# Long-term needs MORE than one year held. A position bought Jan 1 and sold
# Jan 1 the next year is still short-term; the day after that is long.
LONG_TERM_SECONDS = 366 * 24 * 3600


@dataclass(frozen=True)
class TaxProfile:
    """Rates only. No household names, no benefit dollars."""

    federal_st_rate: float
    ar_st_rate: float
    federal_lt_rate: float
    ar_lt_inclusion: float
    filing: str
    state: str


def profile_from_cfg(tax: TaxCfg) -> TaxProfile:
    return TaxProfile(
        federal_st_rate=tax.federal_st_rate,
        ar_st_rate=tax.ar_st_rate,
        federal_lt_rate=tax.federal_lt_rate,
        ar_lt_inclusion=tax.ar_lt_inclusion,
        filing=tax.filing,
        state=tax.state,
    )


def load_tax_profile(cfg: Config) -> TaxProfile:
    """data/<instance>/tax_profile.json overrides rates when present. Gitignored."""
    base = profile_from_cfg(cfg.tax)
    path = cfg.data_dir / "tax_profile.json"
    if not path.is_file():
        return base
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"tax_profile.json unreadable: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("tax_profile.json must be a mapping of rates")
    return TaxProfile(
        federal_st_rate=_rate(raw, "federal_st_rate", base.federal_st_rate),
        ar_st_rate=_rate(raw, "ar_st_rate", base.ar_st_rate),
        federal_lt_rate=_rate(raw, "federal_lt_rate", base.federal_lt_rate),
        ar_lt_inclusion=_rate(raw, "ar_lt_inclusion", base.ar_lt_inclusion),
        filing=str(raw.get("filing", base.filing)),
        state=str(raw.get("state", base.state)),
    )


def _rate(raw: dict, key: str, default: float) -> float:
    if key not in raw:
        return default
    try:
        v = float(raw[key])
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"tax_profile {key} must be a number") from exc
    if v < 0.0 or v > 1.0:
        raise ConfigError(f"tax_profile {key} must be in [0, 1], got {v}")
    return v


def holding_of(hold_seconds: float) -> str:
    """Long only after a full year plus a day. 365 days to the hour is short."""
    return "long" if hold_seconds >= LONG_TERM_SECONDS else "short"


def combined_rate(profile: TaxProfile, holding: str) -> float:
    if holding == "long":
        # AR taxes 50% of LT gain at the ordinary AR rate.
        return profile.federal_lt_rate + profile.ar_lt_inclusion * profile.ar_st_rate
    return profile.federal_st_rate + profile.ar_st_rate


def if_live_tax_usd(realized_pnl: float, hold_seconds: float, profile: TaxProfile) -> float:
    """One ticket, standing alone, with nothing to offset it.

    This is the worst case for a single sale. It is NOT the year's bill — a real
    year nets losses against gains first, which is net_tax_usd. Nothing that
    decides money may read this number. Fees are already inside realized_pnl.
    """
    if realized_pnl <= 0.0:
        return 0.0
    return round_tax(realized_pnl * combined_rate(profile, holding_of(hold_seconds)))


def net_tax_usd(short_net: float, long_net: float, profile: TaxProfile) -> float:
    """A whole year, not one ticket.

    Short nets against short, long against long, and a leftover loss on either
    side kills gain on the other. A net-loss year owes nothing. This does not
    invent a refund and does not claim the $3,000 ordinary-income deduction or a
    carryforward — both would make the estimate smaller than the truth.
    """
    if short_net < 0.0 < long_net:
        take = min(long_net, -short_net)
        short_net += take
        long_net -= take
    elif long_net < 0.0 < short_net:
        take = min(short_net, -long_net)
        long_net += take
        short_net -= take
    owed = 0.0
    if short_net > 0.0:
        owed += short_net * combined_rate(profile, "short")
    if long_net > 0.0:
        owed += long_net * combined_rate(profile, "long")
    return round_tax(owed)
