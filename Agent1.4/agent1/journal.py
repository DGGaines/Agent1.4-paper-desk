"""Plain-English decision lines. Written only after SQLite persist succeeds."""

from __future__ import annotations

from datetime import timezone
from pathlib import Path

from agent1.types import Action, TickCommit, TreasuryEvent


def format_tick(tick: TickCommit) -> str:
    lines: list[str] = []
    stamp = tick.as_of.strftime("%Y-%m-%d %H:%M:%S UTC")
    cap = tick.capital
    lines.append(
        f"{stamp} | CAPITAL | {cap.mode.value.upper()} | {cap.reason}"
    )
    halt = "HALTED" if tick.day.halted else "open"
    lines.append(
        f"{stamp} | DAY | {tick.day.utc_date} | {halt} | "
        f"sod ${tick.day.start_equity:,.2f} flatten ${cap.flatten_equity:,.2f} "
        f"day_pnl ${tick.day.day_pnl:,.2f} trades {tick.day.trades_today}"
        + (" | yesterday lost — risk stays tight" if tick.day.yesterday_lost else "")
    )
    for fill in tick.fills:
        extra = ""
        if fill.side.value == "sell":
            extra = (
                f" proceeds ${fill.proceeds_usd:,.2f} basis ${fill.cost_basis_usd:,.2f} "
                f"pnl ${fill.realized_pnl_usd:,.2f} slip ${fill.slip_vs_mid_usd:,.2f} "
                f"mae ${fill.mae_usd:,.2f} ({fill.mae_pct:.2%}) "
                f"mfe ${fill.mfe_usd:,.2f} ({fill.mfe_pct:.2%}) "
                f"if_live_tax ${fill.if_live_tax_usd:,.2f} {fill.holding} paper={fill.paper}"
            )
        lines.append(
            f"{stamp} | FILL | {fill.side.value.upper()} {fill.symbol} "
            f"qty {fill.qty:.8g} @ {fill.price:.8g} fee {fill.fee_usd or fill.fee:.4f} "
            f"— {fill.reason}{extra}"
        )
    for dec in tick.decisions:
        extra = f" | {dec.details}" if dec.details else ""
        lines.append(
            f"{stamp} | {dec.symbol} | {dec.regime.value.upper()} | {dec.strategy} | "
            f"{dec.action.value.upper()} | {dec.reason}{extra}"
        )
    for lock in tick.pair_locks:
        until = lock.until.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        lines.append(f"{stamp} | LOCK | {lock.symbol} until {until} | {lock.reason}")
    if tick.scan.halted:
        lines.append(f"{stamp} | HALT | daily halt is on — exits still run, no new entries")
    return "\n".join(lines) + "\n"


class Journal:
    def __init__(self, path: Path) -> None:
        self.path = path

    def append_tick(self, tick: TickCommit) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(format_tick(tick))

    def append_treasury(self, event: TreasuryEvent) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stamp = event.ts.strftime("%Y-%m-%d %H:%M:%S UTC")
        line = (
            f"{stamp} | TREASURY | {event.kind.value.upper()} | "
            f"${event.amount:,.2f} | {event.ref} | {event.note}\n"
        )
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line)


def format_decision_line(action: Action, reason: str) -> str:
    return f"{action.value.upper()}: {reason}"
