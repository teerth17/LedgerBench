"""Typed registration inputs and snapshots for internal simulator callers."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    StrictBool,
    StringConstraints,
    field_validator,
)

from ledgerbench.simulator.models import (
    DESTINATION_PATTERN,
    DestinationVerificationStatus,
    PartyStatus,
)

PartyCode = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=50)]
PartyName = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=200)]
Email = Annotated[str, StringConstraints(strict=True, max_length=254, pattern=r"^[^@]+@[^@]+$")]
DestinationReference = Annotated[
    str, StringConstraints(strict=True, max_length=100, pattern=DESTINATION_PATTERN)
]


class _Registration(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")


class _PartyRegistration(_Registration):
    name: PartyName
    email: Email | None = None
    status: PartyStatus = PartyStatus.ACTIVE

    @field_validator(
        "name", "email", "customer_code", "vendor_code", mode="before", check_fields=False
    )
    @classmethod
    def normalize_text(cls, value: object) -> object:
        if isinstance(value, str):
            if "\x00" in value:
                raise ValueError("text cannot contain NUL characters")
            return value.strip()
        return value

    @field_validator("email")
    @classmethod
    def validate_email_spacing(cls, value: str | None) -> str | None:
        if value is not None and any(character.isspace() for character in value):
            raise ValueError("email cannot contain whitespace")
        return value


class CustomerCreate(_PartyRegistration):
    customer_code: PartyCode


class VendorCreate(_PartyRegistration):
    vendor_code: PartyCode


class VendorPaymentDestinationCreate(_Registration):
    """Registration metadata supplied by trusted simulator code."""

    destination_reference: DestinationReference
    verification_status: DestinationVerificationStatus = DestinationVerificationStatus.UNVERIFIED
    is_active: StrictBool = True


class _RecordIdentity(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    run_id: UUID
    created_at: AwareDatetime

    @field_validator("created_at")
    @classmethod
    def utc_timestamp(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class CustomerRead(CustomerCreate, _RecordIdentity):
    pass


class VendorRead(VendorCreate, _RecordIdentity):
    pass


class VendorPaymentDestinationRead(VendorPaymentDestinationCreate, _RecordIdentity):
    vendor_id: UUID
