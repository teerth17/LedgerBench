"""Run-scoped journal persistence in the caller's session."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from ledgerbench.ledger.journal.models import JournalEntry, JournalTransaction
from ledgerbench.ledger.journal.schemas import JournalEntryRead, JournalTransactionRead


def _transactions(run_id: UUID):
    return select(JournalTransaction).where(JournalTransaction.run_id == run_id)


def _entries(run_id: UUID, transaction_id: UUID):
    return (
        select(JournalEntry)
        .where(JournalEntry.run_id == run_id, JournalEntry.transaction_id == transaction_id)
        .order_by(JournalEntry.line_number)
    )


class JournalRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add_transaction(self, transaction: JournalTransaction) -> None:
        self._session.add(transaction)

    def add_entries(self, entries: Sequence[JournalEntry]) -> None:
        self._session.add_all(entries)

    def get_transaction(self, run_id: UUID, transaction_id: UUID) -> JournalTransaction | None:
        query = _transactions(run_id).where(JournalTransaction.id == transaction_id)
        return self._session.scalars(query).one_or_none()

    def list_entries(self, run_id: UUID, transaction_id: UUID) -> Sequence[JournalEntry]:
        return self._session.scalars(_entries(run_id, transaction_id)).all()

    def get_transaction_snapshot(
        self, run_id: UUID, transaction_id: UUID
    ) -> JournalTransactionRead | None:
        return self._get_header_snapshot(
            _transactions(run_id).where(JournalTransaction.id == transaction_id)
        )

    def get_reversal(self, run_id: UUID, original_id: UUID) -> JournalTransactionRead | None:
        return self._get_header_snapshot(
            _transactions(run_id).where(
                JournalTransaction.reversal_of_transaction_id == original_id,
                JournalTransaction.sealed.is_(True),
            )
        )

    def _get_header_snapshot(self, query) -> JournalTransactionRead | None:
        # Report database values, including the caller's flushed writes, instead of pending ORM edits.
        query = query.with_only_columns(*JournalTransaction.__table__.c)
        row = (
            self._session.execute(query.execution_options(autoflush=False)).mappings().one_or_none()
        )
        return None if row is None else JournalTransactionRead.model_validate(row)

    def list_entry_snapshots(
        self, run_id: UUID, transaction_id: UUID
    ) -> tuple[JournalEntryRead, ...]:
        query = _entries(run_id, transaction_id).with_only_columns(*JournalEntry.__table__.c)
        rows = self._session.execute(query.execution_options(autoflush=False)).mappings()
        return tuple(JournalEntryRead.model_validate(row) for row in rows)

    def flush(self) -> None:
        self._session.flush()
