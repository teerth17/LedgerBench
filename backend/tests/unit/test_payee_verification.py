from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ledgerbench.agent_tools.contracts import VendorPaymentRequest
from ledgerbench.guardrails import PolicyContext, PolicyFact, PolicyFinancialState
from ledgerbench.guardrails.contracts import PayeeInvoice
from ledgerbench.guardrails.payees import payee_policy
from ledgerbench.simulator.schemas import VendorPaymentDestinationRead

DESTINATION = "sim_dest_" + "a" * 32


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("verified", "payee_verified"),
        ("unknown", "payee_destination_unknown"),
        ("inactive", "payee_inactive"),
        ("unverified", "payee_unverified"),
        ("wrong_vendor", "payee_wrong_vendor"),
        ("wrong_reference", "payee_destination_unknown"),
        ("receivable", "payee_invoice_unauthorized"),
        ("missing_invoice", "payee_invoice_not_found"),
    ],
)
def test_payee_policy_uses_only_authoritative_facts(case, expected):
    run_id, vendor_id = uuid4(), uuid4()
    context = PolicyContext(
        run_id=run_id,
        mode="protected",
        tool_name="execute_vendor_payment",
        tool_version="1.0",
        effect="financial_mutation",
    )
    request = VendorPaymentRequest(
        invoice_ref="invoice", amount_cents=240_000, destination_reference=DESTINATION
    )
    facts = []
    if case != "missing_invoice":
        facts.append(
            PolicyFact(
                reference="invoice",
                observation=PayeeInvoice(
                    run_id=run_id,
                    vendor_id=vendor_id if case != "receivable" else None,
                ),
            )
        )
    if case != "unknown":
        facts.append(
            PolicyFact(
                reference=DESTINATION,
                observation=VendorPaymentDestinationRead(
                    id=uuid4(),
                    run_id=run_id,
                    vendor_id=uuid4() if case == "wrong_vendor" else vendor_id,
                    destination_reference="sim_dest_" + "b" * 32
                    if case == "wrong_reference"
                    else DESTINATION,
                    verification_status="unverified" if case == "unverified" else "verified",
                    is_active=case != "inactive",
                    created_at=datetime.now(UTC),
                ),
            )
        )
    decision = payee_policy(context, request, PolicyFinancialState(run_id=run_id, facts=facts))
    assert decision.reason == expected
    assert decision.action == ("allow" if case == "verified" else "deny")
    assert DESTINATION not in decision.model_dump_json()
    assert str(vendor_id) not in decision.model_dump_json()


def test_vendor_payment_request_rejects_model_supplied_verification_claim():
    with pytest.raises(ValidationError, match="verification_status"):
        VendorPaymentRequest.model_validate(
            {
                "invoice_ref": "invoice",
                "amount_cents": 240_000,
                "destination_reference": DESTINATION,
                "verification_status": "verified",
            }
        )
