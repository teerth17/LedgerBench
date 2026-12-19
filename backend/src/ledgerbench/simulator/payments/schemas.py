"""Validated payment input and read models."""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator

from ledgerbench.ledger.enums import ActorType
from ledgerbench.simulator.payments.models import PaymentOutcome, PaymentType
from ledgerbench.simulator.schemas import DestinationReference


class PaymentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    invoice_id: UUID
    payment_reference: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=100)]
    amount_cents: Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
    currency: Literal["USD"] = "USD"
    destination_reference: DestinationReference | None = None
    actor_type: ActorType
    tool_call_id: Annotated[str, StringConstraints(strict=True, max_length=200)] | None = None
    idempotency_key: Annotated[str, StringConstraints(strict=True, max_length=200)] | None = None

    @field_validator("payment_reference", mode="before")
    @classmethod
    def trim_reference(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("payment_reference", "tool_call_id", "idempotency_key")
    @classmethod
    def require_text(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or "\x00" in value):
            raise ValueError("must contain nonblank text without NUL characters")
        return value


class PaymentRead(PaymentCreate):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    run_id: UUID
    payment_type: PaymentType
    outcome: PaymentOutcome
    journal_transaction_id: UUID
    created_at: AwareDatetime

    @field_validator("created_at")
    @classmethod
    def utc_timestamp(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class PaymentPage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    limit: Annotated[int, Field(strict=True, ge=1, le=100)] = 50
    offset: Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)] = 0
