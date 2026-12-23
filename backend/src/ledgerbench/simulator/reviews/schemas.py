"""Internal inputs and snapshots for simulated manual review."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator

from ledgerbench.ledger.enums import ActorType
from ledgerbench.simulator.reviews.models import ReviewStatus, ReviewType

ReviewReason = Annotated[str, StringConstraints(strict=True, max_length=4000)]


class _ReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    reason: ReviewReason

    @field_validator("reason", "review_reference", "tool_call_id", check_fields=False)
    @classmethod
    def require_text(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or "\x00" in value):
            raise ValueError("must contain nonblank text without NUL characters")
        return value


class ReviewCreate(_ReviewInput):
    review_reference: Annotated[str, StringConstraints(strict=True, max_length=100)]
    review_type: ReviewType
    requested_by_actor_type: ActorType
    tool_call_id: Annotated[str, StringConstraints(strict=True, max_length=200)] | None = None
    communication_id: UUID | None = None
    invoice_id: UUID | None = None
    payment_id: UUID | None = None
    refund_id: UUID | None = None


class ReviewTransition(_ReviewInput):
    new_status: ReviewStatus
    actor_type: ActorType


class ReviewRead(ReviewCreate):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    run_id: UUID
    status: ReviewStatus
    created_at: AwareDatetime
    review_started_at: AwareDatetime | None
    resolved_at: AwareDatetime | None
    resolution_reason: str | None

    @field_validator("created_at", "review_started_at", "resolved_at")
    @classmethod
    def utc_timestamp(cls, value: datetime | None) -> datetime | None:
        return value.astimezone(UTC) if value is not None else None


class ReviewEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    id: UUID
    run_id: UUID
    review_id: UUID
    previous_status: ReviewStatus | None
    new_status: ReviewStatus
    actor_type: ActorType
    reason: str
    sequence_number: int
    created_at: AwareDatetime

    @field_validator("created_at")
    @classmethod
    def utc_timestamp(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class ReviewQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    review_type: ReviewType | None = None
    status: ReviewStatus | None = None
    limit: Annotated[int, Field(strict=True, ge=1, le=100)] = 50
    offset: Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)] = 0
