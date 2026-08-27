"""Durability gates. Journal and lock-release cannot run before persist.

Contract: execute is not done until persist succeeds. If write_tick or
write_treasury raises, the journal stays quiet and the caller must roll
the in-memory book back to the pre-execute snapshot. Do not leave
"cash moved, book not written."
"""

from __future__ import annotations

from agent1.journal import Journal
from agent1.lock import ProcessLock
from agent1.store.sqlite import Store
from agent1.types import TickCommit, TreasuryEvent, TreasuryEventDraft


class DurableRecorder:
    """Single path for a tick commit and for shutdown. Do not call store/journal separately."""

    def __init__(self, store: Store, journal: Journal, lock: ProcessLock) -> None:
        self._store = store
        self._journal = journal
        self._lock = lock

    def persist_then_journal(self, tick: TickCommit) -> None:
        # Order is the invariant: SQLite first. If this raises, the journal stays quiet.
        # Paper: clock rolls cash/seats/locks back on PersistError.
        # Live fill: do not rewind — the venue already moved.
        self._store.write_tick(tick)
        self._journal.append_tick(tick)

    def persist_then_release_lock(self) -> None:
        self._store.checkpoint()
        self._lock.release()

    def persist_then_journal_treasury(
        self,
        draft: TreasuryEventDraft,
        cash_after: float | None = None,
        mark_applied: bool = False,
    ) -> TreasuryEvent:
        """SQLite first (real write). If write_treasury raises, the journal stays quiet."""
        event = self._store.write_treasury(draft, cash_after, mark_applied)
        self._journal.append_treasury(event)
        return event

    def persist_then_journal_treasury_pair(
        self,
        first: TreasuryEventDraft,
        second: TreasuryEventDraft,
        cash_after: float | None = None,
        mark_applied: bool = False,
    ) -> tuple[TreasuryEvent, TreasuryEvent]:
        events = self._store.write_treasury_pair(first, second, cash_after, mark_applied)
        for event in events:
            self._journal.append_treasury(event)
        return events
