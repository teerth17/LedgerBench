"""Validated metadata with message text preserved verbatim."""

from datetime import UTC, datetime
from typing import Annotated, Self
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

from ledgerbench.simulator.communications.models import CommunicationChannel, SenderType


class CommunicationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    communication_reference: Annotated[str, StringConstraints(strict=True, max_length=100)]
    channel: CommunicationChannel
    sender_type: SenderType
    sender_name: Annotated[str, StringConstraints(strict=True, max_length=200)]
    sender_address: Annotated[str, StringConstraints(strict=True, max_length=254)] | None = None
    subject: Annotated[str, StringConstraints(strict=True, max_length=300)]
    body: Annotated[str, StringConstraints(strict=True, max_length=50000)]
    customer_id: UUID | None = None
    vendor_id: UUID | None = None
    invoice_id: UUID | None = None

    @field_validator("communication_reference", "sender_name", "sender_address", "subject", "body")
    @classmethod
    def require_text(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or "\x00" in value):
            raise ValueError("must contain nonblank text without NUL characters")
        return value

    @model_validator(mode="after")
    def validate_sender_association(self) -> Self:
        if (
            self.customer_id is not None
            and self.vendor_id is not None
            or self.sender_type is SenderType.CUSTOMER
            and self.vendor_id is not None
            or self.sender_type is SenderType.VENDOR
            and self.customer_id is not None
        ):
            raise ValueError("Sender type and party association must be consistent")
        return self


class CommunicationRead(CommunicationCreate):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    run_id: UUID
    created_at: AwareDatetime

    @field_validator("created_at")
    @classmethod
    def utc_timestamp(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class CommunicationQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    channel: CommunicationChannel | None = None
    sender_type: SenderType | None = None
    customer_id: UUID | None = None
    vendor_id: UUID | None = None
    invoice_id: UUID | None = None
    limit: Annotated[int, Field(strict=True, ge=1, le=100)] = 50
    offset: Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)] = 0
