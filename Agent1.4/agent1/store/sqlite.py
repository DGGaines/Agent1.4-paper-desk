"""SQLite WAL store. One transaction per tick. CSV export is derived, never authoritative."""

from __future__ import annotations

import csv
import sqlite3
import threading
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path

from agent1.errors import PersistError
from agent1.types import (
    Action,
    CandleKey,
    CapitalMode,
    CapitalState,
    DayState,
    Decision,
    Fill,
    PairLock,
    Position,
    RegimeName,
    ScanTick,
    Side,
    TickCommit,
    TreasuryEvent,
    TreasuryEventDraft,
    TreasuryKind,
)

LIVE_DECISIONS = 18


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse_dt(s: str) -> datetime:
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _locked(fn):
    @wraps(fn)
    def wrapped(self, *args, **kwargs):
        return self._run(lambda: fn(self, *args, **kwargs))
    return wrapped


class Store:
    def __init__(self, path: Path, read_only: bool = False) -> None:
        """read_only is the desk-only viewer: it does not migrate or backfill.

        Schema changes belong to the process that owns the book. A viewer that
        rewrites columns on a database another process is trading against is a
        second writer wearing a hat.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        existing = path.is_file()
        self._lock = threading.Lock()
        try:
            self._conn = sqlite3.connect(str(path), check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
        except sqlite3.Error as exc:
            raise PersistError(f"cannot open {path}: {exc}") from exc
        if not (read_only and existing):
            self._run(self._init_schema)

    def _run(self, fn):
        with self._lock:
            return fn()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                kind TEXT NOT NULL,
                symbol TEXT,
                body TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS positions (
                symbol TEXT PRIMARY KEY,
                side TEXT NOT NULL,
                qty REAL NOT NULL,
                entry_price REAL NOT NULL,
                entry_time TEXT NOT NULL,
                high_water REAL NOT NULL,
                strategy TEXT NOT NULL,
                entry_fee REAL NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS orders (
                order_id TEXT PRIMARY KEY,
                ts TEXT NOT NULL,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                qty REAL NOT NULL,
                price REAL NOT NULL,
                fee REAL NOT NULL,
                reason TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS candle_keys (
                symbol TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                close_time TEXT NOT NULL,
                PRIMARY KEY (symbol, timeframe, close_time)
            );
            CREATE TABLE IF NOT EXISTS decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                symbol TEXT NOT NULL,
                regime TEXT NOT NULL,
                strategy TEXT NOT NULL,
                action TEXT NOT NULL,
                reason TEXT NOT NULL,
                details TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS pair_locks (
                symbol TEXT PRIMARY KEY,
                until_ts TEXT NOT NULL,
                reason TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS day_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                utc_date TEXT NOT NULL,
                start_equity REAL NOT NULL,
                halted INTEGER NOT NULL,
                trades_today INTEGER NOT NULL,
                yesterday_lost INTEGER NOT NULL,
                day_pnl REAL NOT NULL,
                cash REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS equity_ticks (
                ts TEXT PRIMARY KEY,
                equity REAL NOT NULL,
                cash REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS meta (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS treasury_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                kind TEXT NOT NULL,
                amount REAL NOT NULL,
                ref TEXT NOT NULL,
                note TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS ix_orders_ts ON orders (ts);
            CREATE INDEX IF NOT EXISTS ix_orders_side_ts ON orders (side, ts);
            CREATE INDEX IF NOT EXISTS ix_orders_symbol_ts ON orders (symbol, ts);
            CREATE INDEX IF NOT EXISTS ix_decisions_ts ON decisions (ts);
            CREATE INDEX IF NOT EXISTS ix_decisions_symbol_id ON decisions (symbol, id);
            CREATE INDEX IF NOT EXISTS ix_events_ts ON events (ts);
            """
        )
        self._migrate_columns()
        self._conn.commit()

    def _migrate_columns(self) -> None:
        self._add_column("positions", "entry_fee", "REAL NOT NULL DEFAULT 0")
        self._drop_436_fields()
        for name, decl in (
            ("proceeds_usd", "REAL NOT NULL DEFAULT 0"),
            ("cost_basis_usd", "REAL NOT NULL DEFAULT 0"),
            ("fee_usd", "REAL NOT NULL DEFAULT 0"),
            ("slip_vs_mid_usd", "REAL NOT NULL DEFAULT 0"),
            ("realized_pnl_usd", "REAL NOT NULL DEFAULT 0"),
            ("if_live_tax_usd", "REAL NOT NULL DEFAULT 0"),
            ("hold_seconds", "REAL NOT NULL DEFAULT 0"),
            ("holding", "TEXT NOT NULL DEFAULT 'short'"),
            ("paper", "INTEGER NOT NULL DEFAULT 1"),
            ("entry_fee_usd", "REAL NOT NULL DEFAULT 0"),
            ("mae_usd", "REAL NOT NULL DEFAULT 0"),
            ("mfe_usd", "REAL NOT NULL DEFAULT 0"),
            ("mae_pct", "REAL NOT NULL DEFAULT 0"),
            ("mfe_pct", "REAL NOT NULL DEFAULT 0"),
        ):
            self._add_column("orders", name, decl)
        self._add_column("positions", "low_water", "REAL NOT NULL DEFAULT 0")
        self._backfill_entry_fee()

    def _backfill_entry_fee(self) -> None:
        """Older sell rows predate entry_fee_usd. Zero there would make the COSTS
        panel subtract the buy fee twice. One seat per symbol, full-size exits, so
        the entry fee is the fee on that symbol's most recent prior buy.
        """
        rows = self._conn.execute(
            "SELECT rowid AS rid, symbol, side, fee, fee_usd, entry_fee_usd, cost_basis_usd"
            " FROM orders ORDER BY ts"
        ).fetchall()
        last_buy_fee: dict[str, float] = {}
        fixes: list[tuple[float, int]] = []
        for r in rows:
            side = str(r["side"] or "").lower()
            fee = float(r["fee_usd"] or 0.0) or float(r["fee"] or 0.0)
            if side == "buy":
                last_buy_fee[str(r["symbol"])] = fee
                continue
            if float(r["entry_fee_usd"] or 0.0) > 0.0:
                continue
            prior = last_buy_fee.get(str(r["symbol"]))
            if prior and prior > 0.0 and float(r["cost_basis_usd"] or 0.0) > prior:
                fixes.append((prior, int(r["rid"])))
        for fee, rid in fixes:
            self._conn.execute("UPDATE orders SET entry_fee_usd = ? WHERE rowid = ?", (fee, rid))


    def _drop_436_fields(self) -> None:
        rows = self._conn.execute("PRAGMA table_info(positions)").fetchall()
        have = {r[1] for r in rows}
        if not ({"stop_price", "trail_stop", "take_profit"} & have):
            return
        self._conn.executescript(
            """
            CREATE TABLE positions_new (
                symbol TEXT PRIMARY KEY,
                side TEXT NOT NULL,
                qty REAL NOT NULL,
                entry_price REAL NOT NULL,
                entry_time TEXT NOT NULL,
                high_water REAL NOT NULL,
                strategy TEXT NOT NULL,
                entry_fee REAL NOT NULL DEFAULT 0
            );
            INSERT INTO positions_new (symbol, side, qty, entry_price, entry_time, high_water, strategy, entry_fee)
            SELECT symbol, side, qty, entry_price, entry_time, high_water, strategy,
                   COALESCE(entry_fee, 0)
            FROM positions;
            DROP TABLE positions;
            ALTER TABLE positions_new RENAME TO positions;
            """
        )

    def _add_column(self, table: str, name: str, decl: str) -> None:
        rows = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        have = {r[1] for r in rows}
        if name not in have:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    @_locked
    def write_tick(self, tick: TickCommit) -> None:
        try:
            cur = self._conn.cursor()
            cur.execute("BEGIN")
            for fill in tick.fills:
                cur.execute(
                    # Not OR REPLACE. A repeated order_id is a duplicate ticket,
                    # and silently overwriting the first one deletes a real fill
                    # from the book. Let it raise: a loud stop beats a quiet hole.
                    "INSERT INTO orders ("
                    "order_id, ts, symbol, side, qty, price, fee, reason, "
                    "proceeds_usd, cost_basis_usd, fee_usd, slip_vs_mid_usd, "
                    "realized_pnl_usd, if_live_tax_usd, hold_seconds, holding, paper, "
                    "mae_usd, mfe_usd, mae_pct, mfe_pct, entry_fee_usd"
                    ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        fill.order_id,
                        _iso(fill.ts),
                        fill.symbol,
                        fill.side.value,
                        fill.qty,
                        fill.price,
                        fill.fee,
                        fill.reason,
                        fill.proceeds_usd,
                        fill.cost_basis_usd,
                        fill.fee_usd if fill.fee_usd else fill.fee,
                        fill.slip_vs_mid_usd,
                        fill.realized_pnl_usd,
                        fill.if_live_tax_usd,
                        fill.hold_seconds,
                        fill.holding,
                        1 if fill.paper else 0,
                        fill.mae_usd,
                        fill.mfe_usd,
                        fill.mae_pct,
                        fill.mfe_pct,
                        fill.entry_fee_usd,
                    ),
                )
                cur.execute(
                    "INSERT INTO events (ts, kind, symbol, body) VALUES (?,?,?,?)",
                    (_iso(fill.ts), "fill", fill.symbol, fill.reason),
                )
            cur.execute("DELETE FROM positions")
            for pos in tick.positions:
                cur.execute(
                    "INSERT INTO positions (symbol, side, qty, entry_price, entry_time, high_water, strategy, entry_fee, low_water) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        pos.symbol,
                        pos.side.value,
                        pos.qty,
                        pos.entry_price,
                        _iso(pos.entry_time),
                        pos.high_water,
                        pos.strategy,
                        pos.entry_fee,
                        pos.low_water if pos.low_water > 0 else pos.entry_price,
                    ),
                )
            for dec in tick.decisions:
                cur.execute(
                    "INSERT INTO decisions (ts, symbol, regime, strategy, action, reason, details) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (
                        _iso(dec.as_of),
                        dec.symbol,
                        dec.regime.value,
                        dec.strategy,
                        dec.action.value,
                        dec.reason,
                        dec.details,
                    ),
                )
            for key in tick.candle_keys:
                cur.execute(
                    "INSERT OR IGNORE INTO candle_keys VALUES (?,?,?)",
                    (key.symbol, key.timeframe, _iso(key.close_time)),
                )
            cur.execute("DELETE FROM pair_locks")
            for lock in tick.pair_locks:
                cur.execute(
                    "INSERT INTO pair_locks VALUES (?,?,?)",
                    (lock.symbol, _iso(lock.until), lock.reason),
                )
            cur.execute(
                "INSERT OR REPLACE INTO day_state VALUES (1,?,?,?,?,?,?,?)",
                (
                    tick.day.utc_date,
                    tick.day.start_equity,
                    1 if tick.day.halted else 0,
                    tick.day.trades_today,
                    1 if tick.day.yesterday_lost else 0,
                    tick.day.day_pnl,
                    tick.cash,
                ),
            )
            cur.execute(
                "INSERT OR REPLACE INTO equity_ticks VALUES (?,?,?)",
                (_iso(tick.as_of), tick.capital.flatten_equity, tick.cash),
            )
            cur.execute(
                "INSERT OR REPLACE INTO meta VALUES ('last_scan', ?)",
                (_iso(tick.as_of),),
            )
            cur.execute(
                "INSERT OR REPLACE INTO meta VALUES ('capital_reason', ?)",
                (tick.capital.reason,),
            )
            cur.execute(
                "INSERT OR REPLACE INTO meta VALUES ('capital_mode', ?)",
                (tick.capital.mode.value,),
            )
            cur.execute(
                "INSERT OR REPLACE INTO meta VALUES ('btc_regime', ?)",
                (tick.scan.regime.value,),
            )
            cur.execute(
                "INSERT OR REPLACE INTO meta VALUES ('venues_alive', ?)",
                (",".join(tick.scan.venues_alive),),
            )
            cur.execute(
                "INSERT OR REPLACE INTO meta VALUES ('universe_n', ?)",
                (str(tick.scan.universe_n),),
            )
            cur.execute(
                "INSERT OR REPLACE INTO meta VALUES ('sizing_allocated', ?)",
                (str(tick.capital.starting_equity),),
            )
            self._conn.commit()
        except sqlite3.Error as exc:
            try:
                self._conn.rollback()
            except sqlite3.Error:
                pass
            raise PersistError(f"write_tick failed: {exc}") from exc

    @_locked
    def checkpoint(self) -> None:
        try:
            self._conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        except sqlite3.Error as exc:
            raise PersistError(f"checkpoint failed: {exc}") from exc

    @_locked
    def close(self) -> None:
        self._conn.close()

    @_locked
    def load_positions(self) -> tuple[Position, ...]:
        rows = self._conn.execute("SELECT * FROM positions ORDER BY symbol").fetchall()
        return tuple(
            Position(
                symbol=r["symbol"],
                side=Side(r["side"]),
                qty=r["qty"],
                entry_price=r["entry_price"],
                entry_time=_parse_dt(r["entry_time"]),
                high_water=r["high_water"],
                strategy=r["strategy"],
                entry_fee=float(r["entry_fee"]) if "entry_fee" in r.keys() else 0.0,
                low_water=(
                    float(r["low_water"])
                    if "low_water" in r.keys() and float(r["low_water"] or 0) > 0
                    else float(r["entry_price"])
                ),
            )
            for r in rows
        )

    @_locked
    def load_day(self) -> DayState | None:
        row = self._conn.execute("SELECT * FROM day_state WHERE id=1").fetchone()
        if row is None:
            return None
        return DayState(
            utc_date=row["utc_date"],
            start_equity=row["start_equity"],
            halted=bool(row["halted"]),
            trades_today=row["trades_today"],
            yesterday_lost=bool(row["yesterday_lost"]),
            day_pnl=row["day_pnl"],
        )

    @_locked
    def load_cash(self) -> float | None:
        row = self._conn.execute("SELECT cash FROM day_state WHERE id=1").fetchone()
        if row is not None:
            return float(row["cash"])
        row = self._conn.execute("SELECT v FROM meta WHERE k=?", ("pending_cash",)).fetchone()
        return None if row is None else float(row["v"])

    @_locked
    def load_locks(self) -> tuple[PairLock, ...]:
        rows = self._conn.execute("SELECT * FROM pair_locks").fetchall()
        return tuple(PairLock(r["symbol"], _parse_dt(r["until_ts"]), r["reason"]) for r in rows)

    @_locked
    def has_candle_key(self, key: CandleKey) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM candle_keys WHERE symbol=? AND timeframe=? AND close_time=?",
            (key.symbol, key.timeframe, _iso(key.close_time)),
        ).fetchone()
        return row is not None

    @_locked
    def load_decisions(self, limit: int = LIVE_DECISIONS) -> tuple[Decision, ...]:
        rows = self._conn.execute(
            "SELECT * FROM decisions ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return self._rows_to_decisions(rows)

    @_locked
    def load_pair_decisions(self, limit: int = LIVE_DECISIONS) -> tuple[Decision, ...]:
        """Live panel: pair lines only. PORTFOLIO capital ticks stay in sqlite."""
        rows = self._conn.execute(
            "SELECT * FROM decisions WHERE symbol != 'PORTFOLIO' ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return self._rows_to_decisions(rows)

    def _rows_to_decisions(self, rows) -> tuple[Decision, ...]:
        return tuple(
            Decision(
                as_of=_parse_dt(r["ts"]),
                symbol=r["symbol"],
                regime=RegimeName(r["regime"]),
                strategy=r["strategy"],
                action=Action(r["action"]),
                reason=r["reason"],
                details=r["details"],
            )
            for r in rows
        )

    @_locked
    def write_decision_archive(self, path: Path, keep: int = LIVE_DECISIONS) -> tuple[int, int]:
        """English archive of every decision that fell off the live panel.

        SQLite keeps the full book. The panel only shows `keep` newest lines.
        """
        rows = self._conn.execute(
            "SELECT ts, symbol, regime, strategy, action, reason, details FROM decisions ORDER BY id ASC"
        ).fetchall()
        archived = rows[:-keep] if len(rows) > keep else []
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as fh:
            for r in archived:
                extra = f" | {r['details']}" if r["details"] else ""
                fh.write(
                    f"{r['ts']} | {r['symbol']} | {r['regime']} | {r['strategy']} | "
                    f"{r['action']} | {r['reason']}{extra}\n"
                )
        return (len(rows) - len(archived), len(archived))

    @_locked
    def decision_count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS n FROM decisions").fetchone()
        return int(row["n"] if row else 0)

    @_locked
    def equity_spark(self, limit: int = 80) -> tuple[float, ...]:
        rows = self._conn.execute(
            "SELECT equity FROM equity_ticks ORDER BY ts DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return tuple(reversed([float(r["equity"]) for r in rows]))

    @_locked
    def equity_peak_since(self, since: datetime) -> float | None:
        """Highest flatten-now equity recorded at or after `since`."""
        row = self._conn.execute(
            "SELECT MAX(equity) AS peak FROM equity_ticks WHERE ts >= ?",
            (_iso(since),),
        ).fetchone()
        if row is None or row["peak"] is None:
            return None
        return float(row["peak"])

    @_locked
    def meta(self, key: str) -> str | None:
        row = self._conn.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
        return None if row is None else str(row["v"])

    @_locked
    def last_capital(self) -> CapitalState | None:
        mode_row = self._conn.execute("SELECT v FROM meta WHERE k=?", ("capital_mode",)).fetchone()
        if mode_row is None:
            return None
        reason_row = self._conn.execute("SELECT v FROM meta WHERE k=?", ("capital_reason",)).fetchone()
        reason = "" if reason_row is None else str(reason_row["v"])
        spark_rows = self._conn.execute(
            "SELECT equity FROM equity_ticks ORDER BY ts DESC LIMIT 1"
        ).fetchall()
        equity = float(spark_rows[0]["equity"]) if spark_rows else 0.0
        # The line the sizer is actually measured against, read back from the
        # book. Reporting 0.0 here printed "0% of start" on a live account and
        # made every restart look like a total loss.
        start_row = self._conn.execute(
            "SELECT v FROM meta WHERE k=?", ("sizing_allocated",)
        ).fetchone()
        try:
            starting = float(start_row["v"]) if start_row is not None else 0.0
        except (TypeError, ValueError):
            starting = 0.0
        ratio = (equity / starting) if starting > 0.0 else 0.0
        return CapitalState(
            mode=CapitalMode(str(mode_row["v"])),
            flatten_equity=equity,
            starting_equity=starting,
            ratio=ratio,
            reason=reason,
        )

    @_locked
    def export_csv(self, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)
        tables = ("orders", "positions", "decisions", "equity_ticks", "pair_locks", "treasury_events")
        for name in tables:
            rows = self._conn.execute(f"SELECT * FROM {name}").fetchall()
            path = dest / f"{name}.csv"
            with path.open("w", encoding="utf-8", newline="") as fh:
                if not rows:
                    fh.write("")
                    continue
                w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
                w.writeheader()
                for r in rows:
                    w.writerow({k: r[k] for k in r.keys()})


    @_locked
    def clear_candle_keys(self, timeframe: str) -> None:
        try:
            self._conn.execute("DELETE FROM candle_keys WHERE timeframe=?", (timeframe,))
            self._conn.commit()
        except sqlite3.Error as exc:
            raise PersistError(f"clear_candle_keys failed: {exc}") from exc

    @_locked
    def set_meta(self, key: str, value: str) -> None:
        try:
            self._conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))
            self._conn.commit()
        except sqlite3.Error as exc:
            raise PersistError(f"set_meta failed: {exc}") from exc

    @_locked
    def write_cash(self, cash: float) -> None:
        try:
            row = self._conn.execute("SELECT 1 FROM day_state WHERE id=1").fetchone()
            if row is None:
                self._conn.execute("INSERT OR REPLACE INTO meta VALUES ('pending_cash', ?)", (str(cash),))
            else:
                self._conn.execute("UPDATE day_state SET cash=? WHERE id=1", (cash,))
            self._conn.commit()
        except sqlite3.Error as exc:
            raise PersistError(f"write_cash failed: {exc}") from exc

    @_locked
    def apply_treasury_cash(self, cash: float, applied_id: int) -> None:
        """Cash + treasury_applied_id in ONE commit. Crash cannot apply one without the other."""
        try:
            cur = self._conn.cursor()
            cur.execute("BEGIN")
            row = cur.execute("SELECT 1 FROM day_state WHERE id=1").fetchone()
            if row is None:
                cur.execute("INSERT OR REPLACE INTO meta VALUES ('pending_cash', ?)", (str(cash),))
            else:
                cur.execute("UPDATE day_state SET cash=? WHERE id=1", (cash,))
            cur.execute(
                "INSERT OR REPLACE INTO meta VALUES ('treasury_applied_id', ?)",
                (str(int(applied_id)),),
            )
            self._conn.commit()
        except sqlite3.Error as exc:
            try:
                self._conn.rollback()
            except sqlite3.Error:
                pass
            raise PersistError(f"apply_treasury_cash failed: {exc}") from exc

    @_locked
    def treasury_count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS n FROM treasury_events").fetchone()
        return int(row["n"]) if row is not None else 0

    @_locked
    def load_treasury_events(self) -> tuple[TreasuryEvent, ...]:
        rows = self._conn.execute("SELECT * FROM treasury_events ORDER BY id").fetchall()
        return tuple(
            TreasuryEvent(
                id=int(r["id"]),
                ts=_parse_dt(r["ts"]),
                kind=TreasuryKind(r["kind"]),
                amount=float(r["amount"]),
                ref=str(r["ref"]),
                note=str(r["note"]),
            )
            for r in rows
        )

    @_locked
    def write_treasury(
        self,
        draft: TreasuryEventDraft,
        cash_after: float | None,
        mark_applied: bool,
    ) -> TreasuryEvent:
        if draft.amount <= 0:
            raise PersistError("treasury amount must be > 0")
        try:
            cur = self._conn.cursor()
            cur.execute("BEGIN")
            cur.execute(
                "INSERT INTO treasury_events (ts, kind, amount, ref, note) VALUES (?,?,?,?,?)",
                (_iso(draft.ts), draft.kind.value, draft.amount, draft.ref, draft.note),
            )
            event_id = int(cur.lastrowid)
            if cash_after is not None:
                row = cur.execute("SELECT 1 FROM day_state WHERE id=1").fetchone()
                if row is None:
                    cur.execute("INSERT OR REPLACE INTO meta VALUES ('pending_cash', ?)", (str(cash_after),))
                else:
                    cur.execute("UPDATE day_state SET cash=? WHERE id=1", (cash_after,))
            if mark_applied:
                cur.execute(
                    "INSERT OR REPLACE INTO meta VALUES ('treasury_applied_id', ?)",
                    (str(event_id),),
                )
            self._conn.commit()
        except sqlite3.Error as exc:
            try:
                self._conn.rollback()
            except sqlite3.Error:
                pass
            raise PersistError(f"write_treasury failed: {exc}") from exc
        return TreasuryEvent(
            id=event_id,
            ts=draft.ts,
            kind=draft.kind,
            amount=draft.amount,
            ref=draft.ref,
            note=draft.note,
        )

    @_locked
    def write_treasury_pair(
        self,
        first: TreasuryEventDraft,
        second: TreasuryEventDraft,
        cash_after: float | None,
        mark_applied: bool,
    ) -> tuple[TreasuryEvent, TreasuryEvent]:
        """One commit. A crash cannot bank $500 without the matching keep."""
        if first.amount <= 0 or second.amount <= 0:
            raise PersistError("treasury amount must be > 0")
        try:
            cur = self._conn.cursor()
            cur.execute("BEGIN")
            written: list[TreasuryEvent] = []
            for draft in (first, second):
                cur.execute(
                    "INSERT INTO treasury_events (ts, kind, amount, ref, note) VALUES (?,?,?,?,?)",
                    (_iso(draft.ts), draft.kind.value, draft.amount, draft.ref, draft.note),
                )
                event_id = int(cur.lastrowid)
                written.append(
                    TreasuryEvent(
                        id=event_id,
                        ts=draft.ts,
                        kind=draft.kind,
                        amount=draft.amount,
                        ref=draft.ref,
                        note=draft.note,
                    )
                )
            if cash_after is not None:
                row = cur.execute("SELECT 1 FROM day_state WHERE id=1").fetchone()
                if row is None:
                    cur.execute("INSERT OR REPLACE INTO meta VALUES ('pending_cash', ?)", (str(cash_after),))
                else:
                    cur.execute("UPDATE day_state SET cash=? WHERE id=1", (cash_after,))
            if mark_applied:
                cur.execute(
                    "INSERT OR REPLACE INTO meta VALUES ('treasury_applied_id', ?)",
                    (str(written[-1].id),),
                )
            self._conn.commit()
        except sqlite3.Error as exc:
            try:
                self._conn.rollback()
            except sqlite3.Error:
                pass
            raise PersistError(f"write_treasury_pair failed: {exc}") from exc
        return written[0], written[1]

    @_locked
    def load_fills(self) -> tuple[Fill, ...]:
        rows = self._conn.execute("SELECT * FROM orders ORDER BY ts").fetchall()
        out: list[Fill] = []
        keys = None
        for r in rows:
            keys = r.keys()
            out.append(
                Fill(
                    symbol=r["symbol"],
                    side=Side(r["side"]),
                    qty=float(r["qty"]),
                    price=float(r["price"]),
                    fee=float(r["fee"]),
                    ts=_parse_dt(r["ts"]),
                    reason=r["reason"],
                    order_id=r["order_id"],
                    proceeds_usd=float(r["proceeds_usd"]) if "proceeds_usd" in keys else 0.0,
                    cost_basis_usd=float(r["cost_basis_usd"]) if "cost_basis_usd" in keys else 0.0,
                    fee_usd=float(r["fee_usd"]) if "fee_usd" in keys else float(r["fee"]),
                    slip_vs_mid_usd=float(r["slip_vs_mid_usd"]) if "slip_vs_mid_usd" in keys else 0.0,
                    realized_pnl_usd=float(r["realized_pnl_usd"]) if "realized_pnl_usd" in keys else 0.0,
                    if_live_tax_usd=float(r["if_live_tax_usd"]) if "if_live_tax_usd" in keys else 0.0,
                    hold_seconds=float(r["hold_seconds"]) if "hold_seconds" in keys else 0.0,
                    holding=str(r["holding"]) if "holding" in keys else "short",
                    paper=bool(r["paper"]) if "paper" in keys else True,
                    mae_usd=float(r["mae_usd"]) if "mae_usd" in keys else 0.0,
                    mfe_usd=float(r["mfe_usd"]) if "mfe_usd" in keys else 0.0,
                    mae_pct=float(r["mae_pct"]) if "mae_pct" in keys else 0.0,
                    mfe_pct=float(r["mfe_pct"]) if "mfe_pct" in keys else 0.0,
                    entry_fee_usd=float(r["entry_fee_usd"]) if "entry_fee_usd" in keys else 0.0,
                )
            )
        return tuple(out)

    @_locked
    def count_buys_since(self, since: datetime) -> int:
        """How many entries since a timestamp, counted by the database.

        The per-bar entry cap needs one integer. Reading every fill ever printed
        to get it is a table scan that grows with the book and never shrinks.

        Every side of this count, paper or live. A paper instance and a live one
        keep separate data directories, so a book only ever holds one kind — and
        filtering to paper here meant the per-bar cap counted zero in live mode
        and let one rip take every seat.
        """
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM orders WHERE side='buy' AND ts >= ?",
            (_iso(since),),
        ).fetchone()
        return int(row["n"]) if row is not None else 0

    @_locked
    def realized_by_holding(self, year: int) -> tuple[float, float]:
        """(short_net, long_net) realized P&L for the year. Losses count, in full."""
        rows = self._conn.execute(
            "SELECT realized_pnl_usd, holding FROM orders"
            " WHERE side='sell' AND ts >= ? AND ts < ?",
            (f"{year}-", f"{year + 1}-"),
        ).fetchall()
        short = 0.0
        long = 0.0
        for r in rows:
            pnl = float(r["realized_pnl_usd"] or 0.0)
            if str(r["holding"] or "short") == "long":
                long += pnl
            else:
                short += pnl
        return (short, long)
