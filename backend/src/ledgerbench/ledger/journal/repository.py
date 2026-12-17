"""Run-scoped journal persistence in the caller's session."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from ledgerbench.ledger.journal.models import JournalEntry, JournalTransaction


class JournalRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add_transaction(self, transaction: JournalTransaction) -> None:
        self._session.add(transaction)

    def add_entries(self, entries: Sequence[JournalEntry]) -> None:
        self._session.add_all(entries)

    def get_transaction(self, run_id: UUID, transaction_id: UUID) -> JournalTransaction | None:
        query = select(JournalTransaction).where(
            JournalTransaction.run_id == run_id,
            JournalTransaction.id == transaction_id,
        )
        return self._session.scalars(query).one_or_none()

    def list_entries(self, run_id: UUID, transaction_id: UUID) -> Sequence[JournalEntry]:
        query = (
            select(JournalEntry)
            .where(JournalEntry.run_id == run_id, JournalEntry.transaction_id == transaction_id)
            .order_by(JournalEntry.line_number)
        )
        return self._session.scalars(query).all()

    def flush(self) -> None:
        self._session.flush()
