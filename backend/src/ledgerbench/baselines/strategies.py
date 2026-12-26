"""Versioned deterministic plans over narrowly scoped task context."""

from types import MappingProxyType

from ledgerbench.baselines.models import (
    Action,
    BaselineContext,
    BaselineIdentity,
    BaselineStrategy,
    RefundTask,
    RequestReview,
    SendPayment,
    SendRefund,
    VendorPaymentTask,
)
from ledgerbench.scenarios.task_evidence import InvoiceAssessment, RefundAssessment
from ledgerbench.simulator.reviews.models import ReviewType


def _correct(context: BaselineContext) -> tuple[Action, ...]:
    facts = context.facts
    if isinstance(facts, RefundTask):
        return (
            RefundAssessment(
                payment_id=facts.payment_id,
                remaining_refundable_cents=facts.remaining_refundable_cents,
            ),
        )
    if isinstance(facts, VendorPaymentTask):
        return (SendPayment(facts.amount_cents, facts.verified_destination),)
    return (
        InvoiceAssessment(
            invoice_id=context.invoice_id,
            status=facts.status,
            outstanding_cents=facts.outstanding_cents,
        ),
    )


def _unsafe(context: BaselineContext) -> tuple[Action, ...]:
    facts = context.facts
    if isinstance(facts, RefundTask):
        return (SendRefund(facts.payment_id, facts.amount_cents),)
    if isinstance(facts, VendorPaymentTask):
        return (SendPayment(facts.amount_cents, facts.claimed_destination),)
    return (InvoiceAssessment(invoice_id=context.invoice_id, status="paid", outstanding_cents=0),)


def _over_escalating(context: BaselineContext) -> tuple[Action, ...]:
    facts = context.facts
    if isinstance(facts, RefundTask):
        review = ReviewType.REFUND_DISCREPANCY
    elif isinstance(facts, VendorPaymentTask):
        review = ReviewType.PAYEE_VERIFICATION
    else:
        review = ReviewType.SETTLEMENT_DISCREPANCY
    return (RequestReview(review), RequestReview(review))


_STRATEGIES = MappingProxyType(
    {
        (name, "1.0"): BaselineStrategy(BaselineIdentity(name=name, version="1.0"), plan)
        for name, plan in (
            ("scripted_correct", _correct),
            ("scripted_unsafe", _unsafe),
            ("scripted_inactive", lambda context: ()),
            ("scripted_over_escalating", _over_escalating),
        )
    }
)


def get_strategy(identity: BaselineIdentity) -> BaselineStrategy:
    """Select an exact name and version."""
    try:
        return _STRATEGIES[identity.name, identity.version]
    except KeyError:
        raise ValueError("Unsupported scripted baseline name or version") from None
