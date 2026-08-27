#!/usr/bin/env python3
"""Agent 1 entry. Paper by default. Hands-off. Live stays locked until every GO_LIVE gate is open."""

from __future__ import annotations

import argparse
import sys
import webbrowser
from datetime import datetime, timezone
from pathlib import Path

from agent1.broker import build_broker
from agent1.clock import AgentLoop, utc_now
from agent1.config import default_config_path, load_config, peek_live_enabled
from agent1.errors import ConfigError, LockHeld
from agent1.journal import Journal
from agent1.lock import ProcessLock
from agent1.market.feed import CcxtFeed, FakeFeed
from agent1.notify import Notifier
from agent1.persist import DurableRecorder
from agent1.power import SleepGuard
from agent1.status import desk_state, start_status_thread
from agent1.uptime import stamp_boot
from agent1.store.sqlite import Store
from agent1.treasury import ensure_seed
from agent1.types import MarketSnapshot


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Agent 1 paper trader. Hands-off. No confirmations.")
    p.add_argument("--once", action="store_true", help="one live scan then exit")
    p.add_argument("--status-only", action="store_true", help="serve the desk from disk; do not trade")
    p.add_argument("--config", type=Path, default=None)
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--fake", action="store_true", help="use empty FakeFeed (tests / no network)")
    return p


def _open_desk(cfg) -> None:
    url = f"http://{cfg.status_host}:{cfg.status_port}/"
    try:
        webbrowser.open(url)
    except webbrowser.Error:
        print(f"desk: {url}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    cfg = load_config(args.config)
    if peek_live_enabled(args.config or default_config_path()) and cfg.mode != "live":
        print("live.enabled is true on a non-live config — refusing to pretend. PaperBroker only if this still starts.", file=sys.stderr)

    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    notifier = Notifier(cfg.alerts_path())

    if args.status_only:
        # Read the book, never write it. No seed, no migration: the trading
        # process owns this database and may be running right now.
        store = Store(cfg.db_path(), read_only=True)

        def source():
            return desk_state(cfg, store, utc_now(), None, store.meta("btc_regime") or "—", store.meta("capital_reason") or "")

        start_status_thread(cfg, source)
        if not args.no_browser:
            _open_desk(cfg)
        print(f"desk only http://{cfg.status_host}:{cfg.status_port}/ (read-only)")
        try:
            while True:
                import time
                time.sleep(3600)
        except KeyboardInterrupt:
            return 0

    lock = ProcessLock(cfg.lock_path())
    try:
        lock.acquire()
    except LockHeld as exc:
        notifier.lock_conflict(str(exc))
        print(str(exc), file=sys.stderr)
        return 2

    stamp_boot(cfg, utc_now())

    store = Store(cfg.db_path())
    ensure_seed(store, cfg, utc_now())
    journal = Journal(cfg.journal_path())
    recorder = DurableRecorder(store, journal, lock)
    broker = build_broker(cfg, cash=store.load_cash())
    if args.fake:
        empty = MarketSnapshot(
            marks={},
            books={},
            funding=(),
            btc_4h_bars=(),
            bars={},
            bars_4h={},
            as_of=datetime.now(timezone.utc),
        )
        feed = FakeFeed(empty)
    else:
        feed = CcxtFeed(cfg)

    loop = AgentLoop(cfg, feed, broker, store, recorder, notifier)

    def source():
        snap = loop._last_snapshot
        return desk_state(
            cfg,
            store,
            utc_now(),
            snap,
            loop._last_btc_regime.value,
            loop._last_btc_reason,
        )

    start_status_thread(cfg, source)
    if not args.no_browser:
        _open_desk(cfg)

    guard = SleepGuard()
    guard.prevent_sleep()
    try:
        if args.once:
            loop.run_once()
            return 0
        print(f"agent1 paper  desk http://{cfg.status_host}:{cfg.status_port}/  data {cfg.data_dir}")
        loop.run_forever()
        return 0
    except KeyboardInterrupt:
        return 0
    except (OSError, ConfigError) as exc:
        notifier.hard_error(str(exc))
        return 1
    finally:
        recorder.persist_then_release_lock()
        guard.allow_sleep()


def _crash_log(argv: list[str] | None = None) -> Path:
    """Where a death goes. Never raises — a crash must not crash the crash log."""
    try:
        args = _build_parser().parse_args(argv)
        return load_config(args.config).data_dir / "crash.log"
    except BaseException:
        return Path(__file__).resolve().parent / "data" / "crash.log"


def _record_crash(text: str, argv: list[str] | None = None) -> None:
    # pythonw has no console. Without this, an uncaught death is invisible and the
    # watchdog just bounces the process forever with nothing to read.
    path = _crash_log(argv)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).isoformat()
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"\n===== {stamp} =====\n{text}")
    except OSError:
        pass


if __name__ == "__main__":
    try:
        code = main()
    except SystemExit:
        raise
    except BaseException:
        import traceback

        _record_crash(traceback.format_exc())
        raise
    raise SystemExit(code)
