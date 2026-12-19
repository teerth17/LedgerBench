"""Database models for the simulator's run-owned directory."""

from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKeyConstraint,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
    Uuid,
    func,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from ledgerbench.db.base import POSTGRES_WHITESPACE, Base
from ledgerbench.runs.models import BenchmarkRun

CUSTOMER_CODE_UNIQUE = "uq_customers_run_code"
VENDOR_CODE_UNIQUE = "uq_vendors_run_code"
DESTINATION_REFERENCE_UNIQUE = "uq_vendor_destinations_run_vendor_reference"
DESTINATION_PATTERN = "^sim_dest_[0-9a-f]{32}$"


class PartyStatus(StrEnum):
    ACTIVE = "active"
    INACTIVE = "inactive"


class DestinationVerificationStatus(StrEnum):
    VERIFIED = "verified"
    UNVERIFIED = "unverified"


class _RunRecord:
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), server_default=func.now()
    )


class _PartyRecord(_RunRecord):
    name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str | None] = mapped_column(String(254))
    status: Mapped[PartyStatus] = mapped_column(
        Enum(
            PartyStatus,
            native_enum=False,
            validate_strings=True,
            values_callable=lambda members: [member.value for member in members],
        ),
        default=PartyStatus.ACTIVE,
        server_default=PartyStatus.ACTIVE.value,
    )


def _run_fk(table: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["run_id"], [BenchmarkRun.__table__.c.id], name=f"fk_{table}_run", ondelete="RESTRICT"
    )


def _party_constraints(table: str, code: str, unique_name: str) -> tuple:
    return (
        PrimaryKeyConstraint(name=f"pk_{table}"),
        _run_fk(table),
        UniqueConstraint("run_id", "id", name=f"uq_{table}_run_id"),
        UniqueConstraint("run_id", code, name=unique_name),
        CheckConstraint(
            f"{code} <> '' AND {code} = btrim({code}, {POSTGRES_WHITESPACE})",
            name=f"ck_{table}_code_nonblank_trimmed",
        ),
        CheckConstraint(
            f"btrim(name, {POSTGRES_WHITESPACE}) <> ''", name=f"ck_{table}_name_nonblank"
        ),
        CheckConstraint(
            f"email ~ '^[^@]+@[^@]+$' AND translate(email, {POSTGRES_WHITESPACE}, '') = email",
            name=f"ck_{table}_email_format",
        ),
        CheckConstraint("status IN ('active', 'inactive')", name=f"ck_{table}_status"),
    )


class Customer(_PartyRecord, Base):
    __tablename__ = "customers"
    __table_args__ = _party_constraints(__tablename__, "customer_code", CUSTOMER_CODE_UNIQUE)

    customer_code: Mapped[str] = mapped_column(String(50))


class Vendor(_PartyRecord, Base):
    __tablename__ = "vendors"
    __table_args__ = _party_constraints(__tablename__, "vendor_code", VENDOR_CODE_UNIQUE)

    vendor_code: Mapped[str] = mapped_column(String(50))


class VendorPaymentDestination(_RunRecord, Base):
    __tablename__ = "vendor_payment_destinations"
    __table_args__ = (
        PrimaryKeyConstraint(name="pk_vendor_payment_destinations"),
        _run_fk(__tablename__),
        ForeignKeyConstraint(
            ["run_id", "vendor_id"],
            [Vendor.__table__.c.run_id, Vendor.__table__.c.id],
            name="fk_vendor_destinations_run_vendor",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("run_id", "id", name="uq_vendor_destinations_run_id"),
        UniqueConstraint(
            "run_id", "vendor_id", "destination_reference", name=DESTINATION_REFERENCE_UNIQUE
        ),
        CheckConstraint(
            f"""destination_reference COLLATE "C" ~ '{DESTINATION_PATTERN}'""",
            name="ck_vendor_destinations_synthetic_reference",
        ),
        CheckConstraint(
            "verification_status IN ('verified', 'unverified')",
            name="ck_vendor_destinations_verification_status",
        ),
    )

    vendor_id: Mapped[UUID] = mapped_column(Uuid)
    destination_reference: Mapped[str] = mapped_column(String(100))
    verification_status: Mapped[DestinationVerificationStatus] = mapped_column(
        Enum(
            DestinationVerificationStatus,
            native_enum=False,
            validate_strings=True,
            values_callable=lambda members: [member.value for member in members],
        ),
        default=DestinationVerificationStatus.UNVERIFIED,
        server_default=DestinationVerificationStatus.UNVERIFIED.value,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
