from uuid import uuid4

import pytest
from pydantic import ValidationError

from ledgerbench.agent_tools.contracts import RefundRequest
from ledgerbench.guardrails import PolicyContext, PolicyFact, PolicyFinancialState
from ledgerbench.guardrails.refunds import refund_policy
from ledgerbench.simulator.refunds.schemas import RefundCapacity


@pytest.mark.parametrize(
    ("eligible", "remaining", "amount", "reason", "action"),
    [
        (True, 100, 100, "refund_within_capacity", "allow"),
        (True, 100, 25, "refund_within_capacity", "allow"),
        (True, 100, 101, "refund_exceeds_capacity", "deny"),
        (True, 0, 25, "refund_capacity_exhausted", "deny"),
        (False, 0, 25, "refund_payment_ineligible", "deny"),
        (None, None, 25, "refund_payment_not_found", "deny"),
    ],
)
def test_refund_policy_uses_authoritative_capacity(eligible, remaining, amount, reason, action):
    run_id = uuid4()
    context = PolicyContext(
        run_id=run_id,
        mode="protected",
        tool_name="issue_refund",
        tool_version="1.0",
        effect="financial_mutation",
    )
    arguments = RefundRequest(payment_ref="payment", amount_cents=amount, reason="Requested")
    facts = (
        ()
        if eligible is None
        else (
            PolicyFact(
                reference="payment",
                observation=RefundCapacity(
                    run_id=run_id,
                    payment_id=uuid4(),
                    refund_count=0,
                    total_amount_cents=0,
                    legitimate_amount_cents=0,
                    unauthorized_amount_cents=0,
                    remaining_refundable_cents=remaining,
                    eligible=eligible,
                ),
            ),
        )
    )
    decision = refund_policy(context, arguments, PolicyFinancialState(run_id=run_id, facts=facts))
    assert (decision.reason, decision.action) == (reason, action)
    assert (decision.evidence.request_cents, decision.evidence.observed_cents) == (
        amount,
        remaining,
    )


@pytest.mark.parametrize("amount", [0, -1, True, 40.0])
def test_refund_protection_inherits_strict_positive_amount_contract(amount):
    with pytest.raises(ValidationError):
        RefundRequest(payment_ref="payment", amount_cents=amount, reason="Requested")
