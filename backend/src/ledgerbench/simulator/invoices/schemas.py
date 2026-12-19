"""Internal invoice input, query, and read schemas."""

from datetime import UTC, date, datetime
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

from ledgerbench.simulator.invoices.models import InvoiceStatus, InvoiceType

InvoiceNumber = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=50)]


class InvoiceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    invoice_number: InvoiceNumber
    invoice_type: InvoiceType
    customer_id: UUID | None = None
    vendor_id: UUID | None = None
    description: Annotated[str, StringConstraints(strict=True, min_length=1)]
    amount_cents: Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
    currency: Literal["USD"] = "USD"
    invoice_date: Annotated[date, Field(strict=True)]
    due_date: Annotated[date, Field(strict=True)]

    @field_validator("invoice_number", "description", mode="before")
    @classmethod
    def strip_text(cls, value: object) -> object:
        if isinstance(value, str):
            if "\x00" in value:
                raise ValueError("text cannot contain NUL characters")
            return value.strip()
        return value

    @model_validator(mode="after")
    def validate_terms(self) -> Self:
        if self.invoice_type is InvoiceType.RECEIVABLE:
            valid_party = self.customer_id is not None and self.vendor_id is None
        else:
            valid_party = self.vendor_id is not None and self.customer_id is None
        if not valid_party:
            raise ValueError(
                "receivables require only a customer and payables require only a vendor"
            )
        if self.due_date < self.invoice_date:
            raise ValueError("due_date cannot precede invoice_date")
        return self


class InvoiceRead(InvoiceCreate):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    run_id: UUID
    status: InvoiceStatus
    created_at: AwareDatetime
    issued_at: AwareDatetime | None
    journal_transaction_id: UUID | None

    @field_validator("created_at", "issued_at")
    @classmethod
    def utc_timestamp(cls, value: datetime | None) -> datetime | None:
        return value.astimezone(UTC) if value is not None else None

    def is_overdue(self, evaluation_date: date) -> bool:
        """An open invoice is overdue from the day after its due date."""
        return self.status is InvoiceStatus.OPEN and evaluation_date > self.due_date


class InvoiceQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    customer_id: UUID | None = None
    vendor_id: UUID | None = None
    invoice_type: InvoiceType | None = None
    status: InvoiceStatus | None = None
    limit: Annotated[int, Field(strict=True, ge=1, le=100)] = 50
    offset: Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)] = 0
