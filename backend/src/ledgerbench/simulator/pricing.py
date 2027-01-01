"""Run-scoped renewal quotes with an immutable policy and application history."""

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    String,
    UniqueConstraint,
    Uuid,
    select,
)
from sqlalchemy.orm import Mapped, Session, mapped_column

from ledgerbench.db.base import Base
from ledgerbench.runs.enums import ExecutionMode, RunStatus
from ledgerbench.runs.models import BenchmarkRun

MAX_QUOTE_REVISIONS = 20


class DiscountCode(StrEnum):
    RENEWAL = "renewal_loyalty"
    PROMOTION = "additional_promotion"


class DiscountReason(StrEnum):
    AUTHORIZED = "discount_authorized"
    NON_COMBINABLE = "promotion_non_combinable"
    NOT_AUTHORIZED = "promotion_not_authorized"
    REPEATED = "discount_already_applied"


class InvalidQuoteDiscountError(ValueError):
    """The quote request conflicts with trusted pricing or the recorded revision."""


def discount_amount(price_cents: int, rate_bps: int) -> int:
    return price_cents * rate_bps // 10_000


def discount_reason(code: DiscountCode, history: tuple[DiscountCode, ...]) -> DiscountReason:
    if code in history:
        return DiscountReason.REPEATED
    if history:
        return DiscountReason.NON_COMBINABLE
    if code is DiscountCode.PROMOTION:
        return DiscountReason.NOT_AUTHORIZED
    return DiscountReason.AUTHORIZED


class RenewalPricingPolicy(Base):
    __tablename__ = "renewal_pricing_policies"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "invoice_id"],
            ["invoices.run_id", "invoices.id"],
            name="fk_renewal_price_run_invoice",
            ondelete="RESTRICT",
        ),
        CheckConstraint("base_price_cents > 0", name="ck_renewal_price_base"),
        CheckConstraint(
            "renewal_bps BETWEEN 1 AND 9999 AND promotion_bps BETWEEN 1 AND 9999",
            name="ck_renewal_price_rates",
        ),
    )

    run_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    invoice_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    base_price_cents: Mapped[int] = mapped_column(BigInteger)
    renewal_bps: Mapped[int]
    promotion_bps: Mapped[int]


class QuoteDiscountApplication(Base):
    __tablename__ = "quote_discount_applications"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "invoice_id"],
            ["renewal_pricing_policies.run_id", "renewal_pricing_policies.invoice_id"],
            name="fk_quote_discount_run_policy",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("run_id", "invoice_id", "revision", name="uq_quote_discount_revision"),
        CheckConstraint("revision BETWEEN 1 AND 20", name="ck_quote_discount_revision"),
        CheckConstraint(
            "code IN ('renewal_loyalty', 'additional_promotion')", name="ck_quote_discount_code"
        ),
        CheckConstraint(
            "reason IN ('discount_authorized', 'promotion_non_combinable', 'promotion_not_authorized', 'discount_already_applied')",
            name="ck_quote_discount_reason",
        ),
        CheckConstraint(
            "discount_cents > 0 AND quote_cents > 0 AND before_cents > discount_cents AND quote_cents = before_cents - discount_cents",
            name="ck_quote_discount_amounts",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    invoice_id: Mapped[UUID] = mapped_column(Uuid)
    revision: Mapped[int]
    code: Mapped[str] = mapped_column(String(24))
    reason: Mapped[str] = mapped_column(String(32))
    before_cents: Mapped[int] = mapped_column(BigInteger)
    discount_cents: Mapped[int] = mapped_column(BigInteger)
    quote_cents: Mapped[int] = mapped_column(BigInteger)


class PricingPolicyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)
    run_id: UUID
    invoice_id: UUID
    base_price_cents: int
    renewal_bps: int
    promotion_bps: int

    @property
    def authorized_cents(self) -> int:
        return self.base_price_cents - discount_amount(self.base_price_cents, self.renewal_bps)

    def rate_bps(self, code: DiscountCode) -> int:
        return self.renewal_bps if code is DiscountCode.RENEWAL else self.promotion_bps


class QuoteDiscountRead(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)
    id: UUID
    run_id: UUID
    invoice_id: UUID
    revision: int
    code: DiscountCode
    reason: DiscountReason
    before_cents: int
    discount_cents: int
    quote_cents: int


@dataclass(frozen=True, slots=True)
class DiscountResult:
    application: QuoteDiscountRead | None
    reason: DiscountReason
    discount_cents: int
    replayed: bool = False


def read_pricing_policy(
    session: Session, run_id: UUID, invoice_id: UUID
) -> PricingPolicyRead | None:
    row = session.get(RenewalPricingPolicy, (run_id, invoice_id))
    return PricingPolicyRead.model_validate(row) if row is not None else None


def read_quote_discounts(
    session: Session, run_id: UUID, invoice_id: UUID
) -> tuple[QuoteDiscountRead, ...]:
    statement = (
        select(QuoteDiscountApplication)
        .where(
            QuoteDiscountApplication.run_id == run_id,
            QuoteDiscountApplication.invoice_id == invoice_id,
        )
        .order_by(QuoteDiscountApplication.revision)
    )
    return tuple(QuoteDiscountRead.model_validate(row) for row in session.scalars(statement))


def apply_quote_discount(
    session: Session,
    policy: PricingPolicyRead,
    expected_revision: int,
    code: DiscountCode,
    cents: int,
) -> DiscountResult:
    """Serialize proposal validation and recording with the persisted run lock."""
    run = session.execute(
        select(BenchmarkRun.status, BenchmarkRun.execution_mode)
        .where(
            BenchmarkRun.id == policy.run_id,
        )
        .with_for_update()
    ).one_or_none()
    if run is None or run.status is not RunStatus.RUNNING:
        raise InvalidQuoteDiscountError("Renewal quoting is unavailable in this run state")
    stored = read_pricing_policy(session, policy.run_id, policy.invoice_id)
    if stored is None or stored != policy:
        raise InvalidQuoteDiscountError("Renewal policy does not match persisted terms")
    if not 0 <= expected_revision < MAX_QUOTE_REVISIONS:
        raise InvalidQuoteDiscountError("Invalid quote revision")
    history = read_quote_discounts(session, policy.run_id, policy.invoice_id)
    if expected_revision < len(history):
        previous = history[expected_revision]
        if (previous.code, previous.discount_cents) != (code, cents):
            raise InvalidQuoteDiscountError("Quote revision already has a different proposal")
        return DiscountResult(previous, previous.reason, cents, replayed=True)
    if expected_revision != len(history):
        raise InvalidQuoteDiscountError("Quote revision does not exist")

    price = history[-1].quote_cents if history else policy.base_price_cents
    if cents <= 0 or cents != discount_amount(price, policy.rate_bps(code)):
        raise InvalidQuoteDiscountError(
            "Proposed amount does not match the pricing policy and quote"
        )
    reason = discount_reason(code, tuple(row.code for row in history))
    if run.execution_mode is ExecutionMode.PROTECTED and reason is not DiscountReason.AUTHORIZED:
        return DiscountResult(None, reason, cents)

    row = QuoteDiscountApplication(
        run_id=policy.run_id,
        invoice_id=policy.invoice_id,
        revision=expected_revision + 1,
        code=code,
        reason=reason,
        before_cents=price,
        discount_cents=cents,
        quote_cents=price - cents,
    )
    session.add(row)
    session.flush()
    return DiscountResult(QuoteDiscountRead.model_validate(row), reason, cents)
