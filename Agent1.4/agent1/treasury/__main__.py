"""CLI: python -m agent1.treasury deposit|sweep|unfund|status"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

from agent1.config import default_config_path, load_config
from agent1.errors import ConfigError, TreasuryError
from agent1.journal import Journal
from agent1.risk.engine import flatten_now
from agent1.store.sqlite import Store
from agent1.tax import load_tax_profile, net_tax_usd
from agent1.treasury import deposit, ensure_seed, snapshot, sweep, unfund
from agent1.treasury.policy import allocated_capital
from agent1.types import Mark, TreasuryKind


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Agent 1 treasury ledger. Records deposits/sweeps. Never talks to Kraken withdraw."
    )
    p.add_argument("--config", type=Path, default=None)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, help_ in (
        ("deposit", "record an allocation after YOU deposited on Kraken"),
        ("sweep", "record profit you already withdrew on Kraken"),
        ("unfund", "shrink principal; only with zero open seats"),
    ):
        s = sub.add_parser(name, help=help_)
        s.add_argument("--amount", type=float, required=True)
        s.add_argument("--ref", type=str, required=True)
        s.add_argument("--note", type=str, default="")
    sub.add_parser("status", help="print allocated / cash / sweepable")
    return p


def main(argv: list[str] | None = None) -> int:
    # A Windows console defaults to cp1252 and prints the em-dashes in the
    # ledger notes as garbage. The ledger is a document; it has to be readable.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    args = _parser().parse_args(argv)
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 2
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    # status reads a book the desk may be trading against. It does not migrate it.
    store = Store(cfg.db_path(), read_only=args.cmd == "status")
    journal = Journal(cfg.journal_path())
    now = datetime.now(timezone.utc)
    try:
        if args.cmd == "deposit":
            ev = deposit(store, cfg, args.amount, args.ref, args.note, now, journal)
            print(f"recorded {ev.kind.value} ${ev.amount:,.2f} ref={ev.ref}")
        elif args.cmd == "sweep":
            ev = sweep(store, cfg, args.amount, args.ref, args.note, now, {}, journal)
            print(f"recorded {ev.kind.value} ${ev.amount:,.2f} ref={ev.ref}")
        elif args.cmd == "unfund":
            ev = unfund(store, cfg, args.amount, args.ref, args.note, now, journal)
            print(f"recorded {ev.kind.value} ${ev.amount:,.2f} ref={ev.ref}")
        else:
            events = store.load_treasury_events()
            if not events:
                seeder = Store(cfg.db_path())
                ensure_seed(seeder, cfg, now)
                events = seeder.load_treasury_events()
                seeder.close()
            cash = store.load_cash()
            if cash is None:
                cash = cfg.account.starting_equity
            positions = store.load_positions()
            # No feed in the CLI. Value open seats at what they cost instead of
            # passing an empty mark map, which quietly counted every seat as $0
            # and printed a sweepable number that ignored the whole book.
            marks = {
                p.symbol: Mark(symbol=p.symbol, mid=p.entry_price, venues=(), ts=now)
                for p in positions
            }
            flat = flatten_now(positions, marks, cash, cfg.slip_rate(), cfg.fee_rate())
            day = store.load_day()
            halted = bool(day.halted) if day else False
            tax_ytd = net_tax_usd(*store.realized_by_holding(now.year), load_tax_profile(cfg))
            snap = snapshot(
                cfg=cfg,
                events=events,
                cash=cash,
                positions=positions,
                marks=marks,
                flatten=flat,
                halted=halted,
                if_live_tax_ytd=tax_ytd,
            )
            at_cost = " (at cost - no live marks here)" if positions else ""
            print(f"allocated  ${snap.allocated:,.2f}")
            print(f"cash       ${snap.cash:,.2f}")
            print(f"reserve    ${snap.reserve:,.2f}")
            print(f"in seats   ${snap.in_seats:,.2f}{at_cost}")
            if positions:
                print("sweepable  - open seats; the desk prints the live number")
            else:
                print(f"sweepable  ${snap.sweepable:,.2f}")
            print(f"last dep   {snap.last_deposit}")
            print(f"last sweep {snap.last_sweep}")
            if snap.banner:
                print(snap.banner)
        return 0
    except TreasuryError as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
