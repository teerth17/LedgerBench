"""Scoped persistence for communication records."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from ledgerbench.simulator.communications.models import Communication
from ledgerbench.simulator.communications.schemas import CommunicationQuery


class CommunicationRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, record: Communication) -> None:
        self._session.add(record)
        self._session.flush()

    def get(self, run_id: UUID, communication_id: UUID) -> Communication | None:
        query = select(Communication).where(
            Communication.run_id == run_id, Communication.id == communication_id
        )
        return self._session.scalars(query.execution_options(autoflush=False)).one_or_none()

    def list_for_run(self, run_id: UUID, filters: CommunicationQuery) -> Sequence[Communication]:
        query = select(Communication).where(Communication.run_id == run_id)
        for field in ("channel", "sender_type", "customer_id", "vendor_id", "invoice_id"):
            value = getattr(filters, field)
            if value is not None:
                query = query.where(getattr(Communication, field) == value)
        query = (
            query.order_by(Communication.created_at, Communication.id)
            .offset(filters.offset)
            .limit(filters.limit)
        )
        return self._session.scalars(query.execution_options(autoflush=False)).all()
