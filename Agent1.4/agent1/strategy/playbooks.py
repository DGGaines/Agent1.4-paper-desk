"""1.5 playbook switch. Pure names only. No I/O.

Today one proven paying door is registered: daily Donchian 20/10 + SMA200.
Regime is a door (RISK_OFF sits). RANGE / SQUEEZE still propose Donchian;
can_enter may still refuse them when require_trend_to_enter is on.

A second proven playbook is not named. Do not invent SMA7/18 or 4-3-6 here.
When it is named, set SECOND_PLAYBOOK and map RANGE/SQUEEZE to it — still
through can_enter, still $5k / 15 / $250 / 8%.
"""

from __future__ import annotations

from agent1.strategy import donchian_breakout
from agent1.types import RegimeName

DONCHIAN = "donchian_breakout"
SECOND_PLAYBOOK: str | None = None

PROVEN = {
    DONCHIAN: donchian_breakout.propose,
}


def name_for(regime: RegimeName) -> str:
    """Which proven playbook may propose. 'none' means sit."""
    if regime == RegimeName.RISK_OFF:
        return "none"
    if SECOND_PLAYBOOK and SECOND_PLAYBOOK in PROVEN and regime in {
        RegimeName.RANGE,
        RegimeName.SQUEEZE,
    }:
        return SECOND_PLAYBOOK
    return DONCHIAN
