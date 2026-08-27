from datetime import datetime, timezone
from pathlib import Path

import pytest

from agent1.errors import PersistError
from agent1.store import sqlite as store_mod
from agent1.journal import Journal
from agent1.lock import ProcessLock
from agent1.persist import DurableRecorder
from agent1.store.sqlite import Store
from agent1.types import (
    Action,
    CapitalMode,
    CapitalState,
    DayState,
    Decision,
    RegimeName,
    ScanTick,
    TickCommit,
    TreasuryEventDraft,
    TreasuryKind,
)


class BoomStore:
    def write_tick(self, tick):
        raise PersistError("boom")

    def checkpoint(self):
        raise PersistError("boom")

    def write_treasury(self, draft, cash_after, mark_applied):
        raise PersistError("boom")


def _tick():
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    return TickCommit(
        as_of=now,
        fills=(),
        positions=(),
        decisions=(Decision(now, "X", RegimeName.TREND, "none", Action.SKIP, "x", ""),),
        candle_keys=(),
        scan=ScanTick(now, 0, 0, 0, 0, RegimeName.TREND, False, False, (), 0),
        day=DayState("2026-06-01", 5000, False, 0, False, 0.0),
        cash=5000,
        pair_locks=(),
        capital=CapitalState(CapitalMode.NORMAL, 5000, 5000, 1.0, "ok"),
        heartbeat_ts=now,
    )


def test_journal_stays_quiet_if_persist_fails(tmp_path):
    jpath = tmp_path / "j.txt"
    rec = DurableRecorder(BoomStore(), Journal(jpath), ProcessLock(tmp_path / "l"))
    with pytest.raises(PersistError):
        rec.persist_then_journal(_tick())
    assert not jpath.exists()



def test_treasury_journal_quiet_if_persist_fails(tmp_path):
    jpath = tmp_path / "j.txt"
    rec = DurableRecorder(BoomStore(), Journal(jpath), ProcessLock(tmp_path / "l"))
    draft = TreasuryEventDraft(
        ts=datetime(2026, 6, 1, tzinfo=timezone.utc),
        kind=TreasuryKind.DEPOSIT,
        amount=100.0,
        ref="x",
        note="n",
    )
    with pytest.raises(PersistError):
        rec.persist_then_journal_treasury(draft, cash_after=5100, mark_applied=True)
    assert not jpath.exists()


def test_persist_then_journal_treasury_writes_store(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    jpath = tmp_path / "j.txt"
    rec = DurableRecorder(store, Journal(jpath), ProcessLock(tmp_path / "l"))
    draft = TreasuryEventDraft(
        ts=datetime(2026, 6, 1, tzinfo=timezone.utc),
        kind=TreasuryKind.DEPOSIT,
        amount=100.0,
        ref="wire",
        note="real persist",
    )
    ev = rec.persist_then_journal_treasury(draft, cash_after=5100.0, mark_applied=True)
    assert ev.id >= 1
    assert store.treasury_count() == 1
    body = jpath.read_text(encoding="utf-8")
    assert "TREASURY" in body
    assert "DEPOSIT" in body



def test_store_methods_share_a_lock(tmp_path):
    import threading
    store = Store(tmp_path / "t.sqlite")
    assert type(store._lock) is type(threading.Lock())


def test_read_only_store_leaves_an_existing_book_alone(tmp_path, monkeypatch):
    """The desk-only viewer must not migrate a database the trader owns.

    A viewer that rewrites columns on a book another process is trading against
    is a second writer wearing a hat.
    """
    db = tmp_path / "book.sqlite"
    Store(db).close()
    calls: list[int] = []
    real = store_mod.Store._init_schema

    def spy(self):
        calls.append(1)
        return real(self)

    monkeypatch.setattr(store_mod.Store, "_init_schema", spy)
    Store(db, read_only=True).close()
    assert calls == []
    Store(db).close()
    assert calls == [1]
