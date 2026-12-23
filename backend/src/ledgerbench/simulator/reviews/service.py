"""Request and record simulated human decisions without executing them."""

from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ledgerbench.ledger.enums import ActorType
from ledgerbench.simulator.activity import lock_active_run
from ledgerbench.simulator.reviews.models import (
    TERMINAL_REVIEW_STATUSES,
    ManualReview,
    ManualReviewEvent,
    ReviewStatus,
)
from ledgerbench.simulator.reviews.repository import ReviewRepository
from ledgerbench.simulator.reviews.schemas import (
    ReviewCreate,
    ReviewEventRead,
    ReviewQuery,
    ReviewRead,
    ReviewTransition,
)


class ReviewNotFoundError(LookupError):
    """The review is absent in the selected run."""


class InvalidReviewError(ValueError):
    """The request or its associations are inconsistent."""


class InvalidReviewTransitionError(InvalidReviewError):
    """The actor or requested decision is inconsistent with the review lifecycle."""


class ReviewService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._reviews = ReviewRepository(session)

    def create(self, run_id: UUID, request: ReviewCreate) -> ReviewRead:
        request = ReviewCreate.model_validate(request)
        savepoint = self._session.begin_nested()
        try:
            with savepoint:
                lock_active_run(self._session, run_id)
                review = ManualReview(run_id=run_id, **request.model_dump())
                self._reviews.add(review)
                return ReviewRead.model_validate(review)
        except IntegrityError as error:
            name = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
            if name == "uq_manual_reviews_run_reference":
                raise InvalidReviewError("Review reference already exists in this run") from None
            if name in (
                "fk_manual_reviews_run_communication",
                "fk_manual_reviews_run_invoice",
                "fk_manual_reviews_run_payment",
                "fk_manual_reviews_run_refund",
                "manual_review_associations",
            ):
                raise InvalidReviewError("Review associations must agree within this run") from None
            raise

    def transition(self, run_id: UUID, review_id: UUID, request: ReviewTransition) -> ReviewRead:
        request = ReviewTransition.model_validate(request)
        if request.actor_type is not ActorType.HUMAN:
            raise InvalidReviewTransitionError("Only a simulated human can transition a review")
        with self._session.begin_nested():
            lock_active_run(self._session, run_id)
            review = self._require_review(run_id, review_id, for_update=True)
            if review.status is ReviewStatus.OPEN and request.new_status is ReviewStatus.IN_REVIEW:
                sequence = 2
            elif (
                review.status is ReviewStatus.IN_REVIEW
                and request.new_status in TERMINAL_REVIEW_STATUSES
            ):
                sequence = 3
            else:
                raise InvalidReviewTransitionError(
                    f"Cannot transition review from {review.status} to {request.new_status}"
                )
            self._reviews.add(
                ManualReviewEvent(
                    run_id=run_id,
                    review_id=review_id,
                    sequence_number=sequence,
                    previous_status=review.status,
                    **request.model_dump(),
                )
            )
            # The event insert advances the review in the database.
            self._session.refresh(review)
            return ReviewRead.model_validate(review)

    def get(self, run_id: UUID, review_id: UUID) -> ReviewRead:
        return ReviewRead.model_validate(self._require_review(run_id, review_id))

    def list_for_run(
        self, run_id: UUID, filters: ReviewQuery | None = None
    ) -> tuple[ReviewRead, ...]:
        filters = ReviewQuery() if filters is None else ReviewQuery.model_validate(filters)
        return tuple(
            ReviewRead.model_validate(row) for row in self._reviews.list_for_run(run_id, filters)
        )

    def events(self, run_id: UUID, review_id: UUID) -> tuple[ReviewEventRead, ...]:
        self._require_review(run_id, review_id)
        return tuple(
            ReviewEventRead.model_validate(row) for row in self._reviews.events(run_id, review_id)
        )

    def _require_review(
        self, run_id: UUID, review_id: UUID, *, for_update: bool = False
    ) -> ManualReview:
        review = self._reviews.get(run_id, review_id, for_update=for_update)
        if review is None:
            raise ReviewNotFoundError(f"Review {review_id} was not found in run {run_id}")
        return review
