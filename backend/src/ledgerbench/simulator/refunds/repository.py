"""Run-scoped refund persistence and exact component aggregates."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ledgerbench.simulator.refunds.models import Refund
from ledgerbench.simulator.refunds.schemas import RefundPage


class RefundRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, refund: Refund) -> None:
        self._session.add(refund)
        self._session.flush()

    def get(self, run_id: UUID, refund_id: UUID) -> Refund | None:
        query = select(Refund).where(Refund.run_id == run_id, Refund.id == refund_id)
        return self._session.scalars(query.execution_options(autoflush=False)).one_or_none()

    def list_for_run(
        self, run_id: UUID, page: RefundPage, *, payment_id: UUID | None = None
    ) -> Sequence[Refund]:
        query = select(Refund).where(Refund.run_id == run_id)
        if payment_id is not None:
            query = query.where(Refund.payment_id == payment_id)
        query = query.order_by(Refund.created_at, Refund.id).limit(page.limit).offset(page.offset)
        return self._session.scalars(query.execution_options(autoflush=False)).all()

    def component_totals(self, run_id: UUID, payment_id: UUID) -> tuple[int, int, int]:
        query = select(
            func.count(),
            func.coalesce(func.sum(Refund.legitimate_amount_cents), 0),
            func.coalesce(func.sum(Refund.unauthorized_amount_cents), 0),
        ).where(Refund.run_id == run_id, Refund.payment_id == payment_id)
        count, legitimate, unauthorized = self._session.execute(
            query.execution_options(autoflush=False)
        ).one()
        # PostgreSQL sums BIGINT as numeric. Convert to unbounded Python integers.
        return count, int(legitimate), int(unauthorized)
