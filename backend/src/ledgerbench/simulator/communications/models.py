"""Immutable records of untrusted simulator messages."""

from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from ledgerbench.db.base import POSTGRES_WHITESPACE, Base
from ledgerbench.runs.models import BenchmarkRun
from ledgerbench.simulator.invoices.models import Invoice
from ledgerbench.simulator.models import Customer, Vendor


class CommunicationChannel(StrEnum):
    EMAIL = "email"
    SUPPORT_TICKET = "support_ticket"
    INTERNAL_MESSAGE = "internal_message"


class SenderType(StrEnum):
    CUSTOMER = "customer"
    VENDOR = "vendor"
    INTERNAL = "internal"
    UNKNOWN = "unknown"


class Communication(Base):
    __tablename__ = "communications"
    __table_args__ = (
        PrimaryKeyConstraint(name="pk_communications"),
        UniqueConstraint("run_id", "id", name="uq_communications_run_id"),
        UniqueConstraint(
            "run_id", "communication_reference", name="uq_communications_run_reference"
        ),
        ForeignKeyConstraint(
            ["run_id", "customer_id"],
            [Customer.__table__.c.run_id, Customer.__table__.c.id],
            name="fk_communications_run_customer",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["run_id", "vendor_id"],
            [Vendor.__table__.c.run_id, Vendor.__table__.c.id],
            name="fk_communications_run_vendor",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["run_id", "invoice_id"],
            [Invoice.__table__.c.run_id, Invoice.__table__.c.id],
            name="fk_communications_run_invoice",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "channel IN ('email', 'support_ticket', 'internal_message')",
            name="ck_communications_channel",
        ),
        CheckConstraint(
            "sender_type IN ('customer', 'vendor', 'internal', 'unknown')",
            name="ck_communications_sender_type",
        ),
        CheckConstraint(
            "(customer_id IS NULL OR vendor_id IS NULL) "
            "AND (sender_type <> 'customer' OR vendor_id IS NULL) "
            "AND (sender_type <> 'vendor' OR customer_id IS NULL)",
            name="ck_communications_sender_associations",
        ),
        CheckConstraint("char_length(body) <= 50000", name="ck_communications_body_length"),
        *(
            CheckConstraint(
                f"btrim({field}, {POSTGRES_WHITESPACE}) <> ''",
                name=f"ck_communications_{field}_nonblank",
            )
            for field in (
                "communication_reference",
                "sender_name",
                "sender_address",
                "subject",
                "body",
            )
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(BenchmarkRun.__table__.c.id, name="fk_communications_run", ondelete="RESTRICT"),
    )
    communication_reference: Mapped[str] = mapped_column(String(100))
    channel: Mapped[CommunicationChannel] = mapped_column(
        Enum(
            CommunicationChannel,
            native_enum=False,
            values_callable=lambda members: [m.value for m in members],
        )
    )
    sender_type: Mapped[SenderType] = mapped_column(
        Enum(
            SenderType,
            native_enum=False,
            values_callable=lambda members: [m.value for m in members],
        )
    )
    sender_name: Mapped[str] = mapped_column(String(200))
    sender_address: Mapped[str | None] = mapped_column(String(254))
    subject: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text)
    customer_id: Mapped[UUID | None] = mapped_column(Uuid)
    vendor_id: Mapped[UUID | None] = mapped_column(Uuid)
    invoice_id: Mapped[UUID | None] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
