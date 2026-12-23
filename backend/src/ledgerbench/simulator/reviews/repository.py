"""Scoped review requests and ordered event reads."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from ledgerbench.simulator.reviews.models import ManualReview, ManualReviewEvent
from ledgerbench.simulator.reviews.schemas import ReviewQuery


class ReviewRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, record: ManualReview | ManualReviewEvent) -> None:
        self._session.add(record)
        self._session.flush()

    def get(
        self, run_id: UUID, review_id: UUID, *, for_update: bool = False
    ) -> ManualReview | None:
        query = select(ManualReview).where(
            ManualReview.run_id == run_id, ManualReview.id == review_id
        )
        if for_update:
            query = query.with_for_update()
        return self._session.scalars(
            query.execution_options(autoflush=False, populate_existing=True)
        ).one_or_none()

    def list_for_run(self, run_id: UUID, filters: ReviewQuery) -> Sequence[ManualReview]:
        query = select(ManualReview).where(ManualReview.run_id == run_id)
        if filters.review_type is not None:
            query = query.where(ManualReview.review_type == filters.review_type)
        if filters.status is not None:
            query = query.where(ManualReview.status == filters.status)
        query = (
            query.order_by(ManualReview.created_at, ManualReview.id)
            .offset(filters.offset)
            .limit(filters.limit)
        )
        return self._session.scalars(
            query.execution_options(autoflush=False, populate_existing=True)
        ).all()

    def events(self, run_id: UUID, review_id: UUID) -> Sequence[ManualReviewEvent]:
        query = (
            select(ManualReviewEvent)
            .where(ManualReviewEvent.run_id == run_id, ManualReviewEvent.review_id == review_id)
            .order_by(ManualReviewEvent.sequence_number)
        )
        return self._session.scalars(query.execution_options(autoflush=False)).all()
