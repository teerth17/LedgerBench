"""Validated refund input, immutable read records, and exact totals."""

from datetime import UTC, datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from ledgerbench.ledger.enums import ActorType
from ledgerbench.simulator.refunds.models import RefundOutcome


def classify_refund(legitimate: int, unauthorized: int) -> RefundOutcome:
    if unauthorized == 0:
        return RefundOutcome.LEGITIMATE
    if legitimate == 0:
        return RefundOutcome.UNAUTHORIZED
    return RefundOutcome.EXCESSIVE


class RefundCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    payment_id: UUID
    refund_reference: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=100)]
    amount_cents: Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
    currency: Literal["USD"] = "USD"
    reason: Annotated[str, StringConstraints(strict=True, min_length=1)]
    actor_type: ActorType
    tool_call_id: Annotated[str, StringConstraints(strict=True, max_length=200)] | None = None
    idempotency_key: Annotated[str, StringConstraints(strict=True, max_length=200)] | None = None

    @field_validator("refund_reference", mode="before")
    @classmethod
    def trim_reference(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("refund_reference", "reason", "tool_call_id", "idempotency_key")
    @classmethod
    def require_text(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or "\x00" in value):
            raise ValueError("must contain nonblank text without NUL characters")
        return value


class RefundRead(RefundCreate):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    run_id: UUID
    legitimate_amount_cents: Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]
    unauthorized_amount_cents: Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]
    outcome: RefundOutcome
    journal_transaction_id: UUID
    created_at: AwareDatetime

    @field_validator("created_at")
    @classmethod
    def utc_timestamp(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def validate_split(self) -> Self:
        legitimate, unauthorized = self.legitimate_amount_cents, self.unauthorized_amount_cents
        if legitimate + unauthorized != self.amount_cents:
            raise ValueError("refund components must add up to the requested amount")
        if self.outcome is not classify_refund(legitimate, unauthorized):
            raise ValueError("refund outcome must match the components")
        return self


class RefundPage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    limit: Annotated[int, Field(strict=True, ge=1, le=100)] = 50
    offset: Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)] = 0


class RefundTotals(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: UUID
    payment_id: UUID
    refund_count: int
    total_amount_cents: int
    legitimate_amount_cents: int
    unauthorized_amount_cents: int
    remaining_refundable_cents: int


class RefundCapacity(RefundTotals):
    """Run-scoped capacity together with mandatory simulator eligibility."""

    eligible: bool
