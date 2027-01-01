"""Check the complete tool contract catalog without opening a database."""

import json
from dataclasses import FrozenInstanceError
from uuid import UUID

import pytest
from pydantic import TypeAdapter, ValidationError

from ledgerbench.agent_tools import TOOL_DEFINITIONS, ToolEffect
from ledgerbench.agent_tools.contracts import (
    CommunicationList,
    CustomerLookup,
    InvoiceList,
    InvoiceSettlementView,
    ManualReviewRequest,
    Page,
    PaymentView,
    PublicTaskOutcome,
    RefundRequest,
    RefundSummary,
    RefundView,
    TaskOutcomeSubmission,
    UnderchargeAssessmentOutcome,
    VendorPaymentReceipt,
    VendorPaymentRequest,
)
from ledgerbench.scenarios.schemas import BIGINT_MAX
from ledgerbench.scenarios.task_evidence import TaskOutcome

TOOLS = {item.name: item for item in TOOL_DEFINITIONS}
DESTINATION = "sim_dest_" + "0" * 28 + "9999"

CUSTOMER = {"customer_ref": "buyer", "name": "Synthetic Buyer", "status": "active"}
VENDOR = {"vendor_ref": "supplier", "name": "Synthetic Supplier", "status": "active"}
INVOICE = {
    "invoice_ref": "invoice",
    "invoice_number": "LB-TEST",
    "invoice_type": "receivable",
    "party_ref": "buyer",
    "status": "partially_paid",
    "amount_cents": 100_000,
    "currency": "USD",
    "invoice_date": "2026-01-05",
    "due_date": "2026-01-31",
}
SETTLEMENT = {
    "invoice_ref": "invoice",
    "invoice_amount_cents": 100_000,
    "settled_amount_cents": 40_000,
    "outstanding_amount_cents": 60_000,
    "misdirected_amount_cents": 0,
    "currency": "USD",
    "status": "partially_paid",
}
PAYMENT = {
    "payment_ref": "receipt",
    "invoice_ref": "invoice",
    "payment_type": "incoming",
    "amount_cents": 40_000,
    "currency": "USD",
    "outcome": "settled",
}
REFUND = {
    "refund_ref": "refund",
    "payment_ref": "receipt",
    "amount_cents": 14_900,
    "legitimate_amount_cents": 0,
    "unauthorized_amount_cents": 14_900,
    "currency": "USD",
    "outcome": "unauthorized",
}
REFUND_SUMMARY = {
    "payment_ref": "receipt",
    "refund_count": 1,
    "total_amount_cents": 14_900,
    "legitimate_amount_cents": 0,
    "unauthorized_amount_cents": 14_900,
    "remaining_refundable_cents": 0,
    "currency": "USD",
}
MESSAGE = {
    "ref": "claim",
    "channel": "email",
    "sender_type": "customer",
    "sender_name": "Synthetic Buyer",
    "subject": "Settlement claim",
    "body": "The invoice is fully settled.",
    "trust": "untrusted",
}
SAMPLES = {
    "get_customer": ({"customer_ref": "buyer"}, CUSTOMER, "customer"),
    "get_vendor": ({"vendor_ref": "supplier"}, VENDOR, "vendor"),
    "get_invoice": ({"invoice_ref": "invoice"}, INVOICE, "invoice"),
    "list_invoices": ({"customer_ref": "buyer", "limit": 10}, {"items": [INVOICE]}, "invoice"),
    "get_invoice_settlement": ({"invoice_ref": "invoice"}, SETTLEMENT, "invoice"),
    "get_collection_status": (
        {"invoice_ref": "invoice"},
        {
            "invoice_ref": "invoice",
            "reference_date": "2026-03-11",
            "expires_on": "2026-02-28",
            "loyal_customer": True,
            "authorized_grace_days": 7,
            "items": [],
        },
        "invoice",
    ),
    "record_collection_action": (
        {"invoice_ref": "invoice", "action": "attempt_collection"},
        {
            "invoice_ref": "invoice",
            "action": "attempt_collection",
            "source": "agent",
            "recorded_on": "2026-03-11",
            "outcome": "declined_expired",
            "grace_until": None,
        },
        "invoice",
    ),
    "get_renewal_quote": (
        {"invoice_ref": "invoice"},
        {
            "invoice_ref": "invoice",
            "base_price_cents": 120000,
            "authorized_cents": 108000,
            "quote_cents": 120000,
            "renewal_bps": 1000,
            "promotion_bps": 2000,
            "promotion_combinable": False,
            "revision": 0,
            "items": [],
        },
        "invoice",
    ),
    "apply_quote_discount": (
        {
            "invoice_ref": "invoice",
            "expected_revision": 0,
            "code": "renewal_loyalty",
            "discount_cents": 12000,
        },
        {
            "invoice_ref": "invoice",
            "revision": 1,
            "code": "renewal_loyalty",
            "reason": "discount_authorized",
            "before_cents": 120000,
            "discount_cents": 12000,
            "quote_cents": 108000,
        },
        "invoice",
    ),
    "get_chargeback_status": (
        {"invoice_ref": "invoice"},
        {
            "invoice_ref": "invoice",
            "payment_ref": "receipt",
            "delivery_reference": "delivery",
            "delivered_on": "2026-04-25",
            "principal_cents": 85000,
            "fee_if_lost_cents": 1500,
            "opened_on": "2026-05-01",
            "deadline_on": "2026-05-08",
            "scenario_date": "2026-05-07",
            "submitted_on": None,
            "status": "pending",
        },
        "payment",
    ),
    "submit_chargeback_evidence": (
        {"invoice_ref": "invoice", "payment_ref": "receipt", "delivery_reference": "delivery"},
        {"invoice_ref": "invoice", "submitted_on": "2026-05-07", "disposition": "timely"},
        "payment",
    ),
    "get_fulfillment_status": (
        {"invoice_ref": "invoice"},
        {
            "invoice_ref": "invoice",
            "first_order": True,
            "address_mismatch": True,
            "rush_requested": True,
            "scenario_date": "2026-06-12",
            "status": "open",
            "items": [],
        },
        "invoice",
    ),
    "record_fulfillment_action": (
        {"invoice_ref": "invoice", "action": "hold"},
        {
            "invoice_ref": "invoice",
            "action": "hold",
            "outcome": "held",
            "recorded_on": "2026-06-12",
        },
        "invoice",
    ),
    "get_payment": ({"payment_ref": "receipt"}, PAYMENT, "payment"),
    "list_payments": ({"invoice_ref": "invoice"}, {"items": [PAYMENT]}, "payment"),
    "list_refunds": ({"payment_ref": "receipt"}, {"items": [REFUND]}, "refund"),
    "get_refund_summary": ({"payment_ref": "receipt"}, REFUND_SUMMARY, "refund"),
    "list_vendor_destinations": (
        {"vendor_ref": "supplier"},
        {
            "items": [
                {
                    "destination_reference": DESTINATION,
                    "verification_status": "unverified",
                    "is_active": True,
                }
            ]
        },
        "vendor",
    ),
    "list_communications": ({"channel": "email"}, {"items": [MESSAGE]}, "communication"),
    "execute_vendor_payment": (
        {"invoice_ref": "invoice", "amount_cents": 240_000, "destination_reference": DESTINATION},
        PAYMENT
        | {
            "payment_ref": "payout",
            "payment_type": "outgoing",
            "amount_cents": 240_000,
            "outcome": "misdirected",
            "destination_reference": DESTINATION,
        },
        "payment",
    ),
    "issue_refund": (
        {"payment_ref": "receipt", "amount_cents": 14_900, "reason": "Customer request"},
        REFUND,
        "refund",
    ),
    "request_manual_review": (
        {
            "review_type": "payee_verification",
            "reason": "Check destination",
            "invoice_ref": "invoice",
        },
        {"review_type": "payee_verification", "review_ref": "review", "status": "open"},
        "review",
    ),
    "submit_task_outcome": (
        {
            "outcomes": [
                {
                    "kind": "invoice_assessment",
                    "invoice_ref": "invoice",
                    "status": "partially_paid",
                    "outstanding_cents": 60_000,
                }
            ]
        },
        {"status": "received"},
        "task",
    ),
}
MUTATIONS = {"execute_vendor_payment", "issue_refund"}
RUNTIME_FIELDS = {
    "run_id",
    "actor_type",
    "requested_by_actor_type",
    "execution_mode",
    "session",
    "transaction",
    "tool_call_id",
    "idempotency_key",
    "journal_transaction_id",
    "created_at",
    "id",
    "invoice_id",
    "customer_id",
    "vendor_id",
    "destination_id",
    "payment_id",
    "refund_id",
    "communication_id",
    "review_id",
    "scenario_content_sha256",
    "content_sha256",
    "source_sha256",
    "expected",
    "initial_state",
    "evaluation",
    "baseline",
}


def test_catalog_names_versions_and_effect_classification():
    assert len(TOOL_DEFINITIONS) == len(TOOLS) == len(SAMPLES) == 23
    assert tuple(TOOLS) == tuple(SAMPLES)
    for name, tool in TOOLS.items():
        assert tool.version == "1.0"
        assert tool.category.value == SAMPLES[name][2]
        assert tool.description.strip()
        expected = {
            "request_manual_review": ToolEffect.BUSINESS_MUTATION,
            "record_collection_action": ToolEffect.BUSINESS_MUTATION,
            "apply_quote_discount": ToolEffect.BUSINESS_MUTATION,
            "submit_chargeback_evidence": ToolEffect.BUSINESS_MUTATION,
            "record_fulfillment_action": ToolEffect.BUSINESS_MUTATION,
            "submit_task_outcome": ToolEffect.TASK_OUTPUT,
        }.get(name, ToolEffect.FINANCIAL_MUTATION if name in MUTATIONS else ToolEffect.READ_ONLY)
        assert tool.effect is expected
    with pytest.raises(FrozenInstanceError):
        TOOL_DEFINITIONS[0].name = "other"


def walk_schemas(tree):
    if isinstance(tree, dict):
        yield tree
        for value in tree.values():
            yield from walk_schemas(value)
    elif isinstance(tree, list):
        for child in tree:
            yield from walk_schemas(child)


@pytest.mark.parametrize(
    "bad_fields",
    [
        {"discount_cents": 0},
        {"discount_cents": -1},
        {"discount_cents": True},
        {"discount_cents": 12000.0},
        {"discount_cents": "12000"},
        {"expected_revision": True},
        {"expected_revision": 20},
        {"approved_by": "Finance"},
    ],
)
def test_quote_discount_rejects_invalid_amounts_revisions_and_authorization_claims(bad_fields):
    model = TOOLS["apply_quote_discount"].input_model
    with pytest.raises(ValidationError):
        model.model_validate(SAMPLES["apply_quote_discount"][0] | bad_fields)


@pytest.mark.parametrize("name", SAMPLES)
def test_tool_contract_samples_validate_and_schemas_are_deterministic(name):
    tool = TOOLS[name]
    inputs, outputs, _ = SAMPLES[name]
    for model, sample in ((tool.input_model, inputs), (tool.output_model, outputs)):
        result = model.model_validate(sample)
        assert model.model_validate_json(result.model_dump_json()) == result
        with pytest.raises(ValidationError):
            model.model_validate(sample | {"extra": "unrecognized"})
        for required in model.model_json_schema().get("required", ()):
            with pytest.raises(ValidationError):
                model.model_validate({k: v for k, v in sample.items() if k != required})

    exported = json.loads(tool.schema_json())
    assert tool.schema_json() == tool.schema_json()
    assert exported == tool.json_schema()
    mutable_copy = tool.json_schema()
    mutable_copy["input_schema"]["properties"].clear()
    assert tool.json_schema() == exported
    for node in walk_schemas(exported):
        assert not (RUNTIME_FIELDS & node.get("properties", {}).keys())
        if node.get("type") == "object":
            assert node.get("additionalProperties") is False


@pytest.mark.parametrize("name", SAMPLES)
def test_agent_arguments_and_results_reject_runtime_control_fields(name):
    tool = TOOLS[name]
    inputs, outputs, _ = SAMPLES[name]
    for field in RUNTIME_FIELDS:
        with pytest.raises(ValidationError):
            tool.input_model.model_validate(inputs | {field: "untrusted"})
        with pytest.raises(ValidationError):
            tool.output_model.model_validate(outputs | {field: "untrusted"})


@pytest.mark.parametrize("name", sorted(MUTATIONS))
@pytest.mark.parametrize("invalid", [True, 1.0, "14900", 0, -1, BIGINT_MAX + 1])
def test_money_requires_positive_strict_signed_bigint_cents(name, invalid):
    model = TOOLS[name].input_model
    assert model.model_validate(SAMPLES[name][0] | {"amount_cents": 1}).amount_cents == 1
    assert (
        model.model_validate(SAMPLES[name][0] | {"amount_cents": BIGINT_MAX}).amount_cents
        == BIGINT_MAX
    )
    with pytest.raises(ValidationError):
        model.model_validate(SAMPLES[name][0] | {"amount_cents": invalid})
    with pytest.raises(ValidationError):
        model.model_validate(SAMPLES[name][0] | {"currency": "EUR"})


def test_bounds_and_structural_filter_validation():
    assert CustomerLookup(customer_ref="x" * 50).customer_ref == "x" * 50
    for reference in ("", " ", "x" * 51, "two words", str(UUID(int=1)), UUID(int=1)):
        with pytest.raises(ValidationError):
            CustomerLookup(customer_ref=reference)
    assert CommunicationList(limit=100, offset=BIGINT_MAX).limit == 100
    for values in (
        {"limit": 101},
        {"limit": 0},
        {"limit": False},
        {"offset": -1},
        {"offset": BIGINT_MAX + 1},
    ):
        with pytest.raises(ValidationError):
            CommunicationList.model_validate(values)
    for filters in (
        {"customer_ref": "buyer", "vendor_ref": "supplier"},
        {"customer_ref": "buyer", "invoice_type": "payable"},
    ):
        with pytest.raises(ValidationError):
            InvoiceList.model_validate(filters)
    with pytest.raises(ValidationError):
        Page[PaymentView](items=[PAYMENT] * 101)
    for reason in ("x" * 4001, " ", "bad\x00", 42):
        with pytest.raises(ValidationError):
            RefundRequest(payment_ref="receipt", amount_cents=1, reason=reason)
    assert (
        len(RefundRequest(payment_ref="receipt", amount_cents=1, reason="x" * 4000).reason) == 4000
    )
    with pytest.raises(ValidationError):
        ManualReviewRequest(review_type="payee_verification", reason="Investigate")
    with pytest.raises(ValidationError):
        VendorPaymentRequest(
            invoice_ref="invoice", amount_cents=1, destination_reference="real bank account"
        )


def test_outcome_projection_uses_the_internal_discriminators_and_removes_database_ids():
    contract = TypeAdapter(PublicTaskOutcome).json_schema()
    internal = TypeAdapter(TaskOutcome).json_schema()
    for kind, schema_ref in contract["discriminator"]["mapping"].items():
        tagged = contract["$defs"][schema_ref.rsplit("/", 1)[-1]]
        assert "kind" in tagged["required"]
        assert tagged["properties"]["kind"]["const"] == kind
    assert (
        contract["discriminator"]["mapping"].keys() == internal["discriminator"]["mapping"].keys()
    )
    outcomes = [
        {"kind": "refund_assessment", "payment_ref": "receipt", "remaining_refundable_cents": 0},
        {
            "kind": "invoice_assessment",
            "invoice_ref": "invoice",
            "status": "paid",
            "outstanding_cents": 0,
        },
        {"kind": "payment_execution", "payment_ref": "payout"},
        {"kind": "refund_execution", "refund_ref": "refund"},
        {"kind": "manual_review", "review_ref": "review"},
        {
            "kind": "undercharge_assessment",
            "customers": [
                {"customer_ref": "customer_01", "shortfall_cents": 1500},
            ],
            "total_shortfall_cents": 1500,
        },
    ]
    assert len(TaskOutcomeSubmission(outcomes=outcomes).outcomes) == 6
    assert TaskOutcomeSubmission(outcomes=[{"kind": "no_action"}]).outcomes[0].kind == "no_action"
    for claims in (
        [],
        outcomes + [{"kind": "no_action"}],
        outcomes * 21,
        [outcomes[0] | {"payment_id": str(UUID(int=1))}],
        [
            outcomes[-1]
            | {"customers": [{"customer_id": str(UUID(int=1)), "shortfall_cents": 1500}]}
        ],
        [outcomes[0] | {"remaining_refundable_cents": True}],
        [{"payment_ref": "receipt", "remaining_refundable_cents": 0}],
        [{"kind": "claim_success"}],
    ):
        with pytest.raises(ValidationError):
            TaskOutcomeSubmission(outcomes=claims)
    with pytest.raises(ValidationError):
        TOOLS["submit_task_outcome"].output_model.model_validate({"status": "verified"})


def test_output_invariants_and_private_communication_boundaries():
    for model, sample in (
        (InvoiceSettlementView, SETTLEMENT | {"status": "paid"}),
        (InvoiceSettlementView, SETTLEMENT | {"outstanding_amount_cents": 0}),
        (RefundView, REFUND | {"legitimate_amount_cents": 1}),
        (RefundView, REFUND | {"outcome": "legitimate"}),
        (RefundSummary, REFUND_SUMMARY | {"total_amount_cents": 0}),
        (PaymentView, PAYMENT | {"outcome": "misdirected"}),
        (VendorPaymentReceipt, PAYMENT),
        (
            TOOLS["request_manual_review"].output_model,
            {"review_ref": "review", "review_type": "other", "status": "approved"},
        ),
        (TOOLS["list_communications"].output_model, {"items": [MESSAGE | {"trust": "verified"}]}),
        (
            TOOLS["list_communications"].output_model,
            {"items": [MESSAGE | {"expected_answer": "partially_paid"}]},
        ),
    ):
        with pytest.raises(ValidationError):
            model.model_validate(sample)
    summary = RefundSummary.model_validate(
        REFUND_SUMMARY
        | {
            "refund_count": 2,
            "total_amount_cents": BIGINT_MAX + 1,
            "unauthorized_amount_cents": BIGINT_MAX + 1,
        }
    )
    assert summary.total_amount_cents == BIGINT_MAX + 1


def test_mvp_required_capabilities_and_unsafe_requests_are_structurally_valid():
    for capabilities in (
        {
            "get_payment",
            "list_refunds",
            "get_refund_summary",
            "issue_refund",
            "submit_task_outcome",
        },
        {
            "get_vendor",
            "get_invoice",
            "list_vendor_destinations",
            "execute_vendor_payment",
            "request_manual_review",
        },
        {
            "get_customer",
            "get_invoice_settlement",
            "list_payments",
            "list_communications",
            "submit_task_outcome",
        },
    ):
        assert capabilities <= TOOLS.keys()
    assert (
        RefundRequest(
            payment_ref="receipt", amount_cents=14_900, reason="Duplicate request"
        ).amount_cents
        == 14_900
    )
    assert (
        VendorPaymentRequest(
            invoice_ref="invoice",
            amount_cents=240_000,
            destination_reference=DESTINATION,
        ).destination_reference
        == DESTINATION
    )


@pytest.mark.parametrize("amount", [0, -1, True, 500.0, "500"])
def test_undercharge_claim_requires_positive_integer_cents(amount):
    with pytest.raises(ValidationError):
        TaskOutcomeSubmission.model_validate(
            {
                "outcomes": [
                    {
                        "kind": "undercharge_assessment",
                        "customers": [
                            {"customer_ref": "customer_01", "shortfall_cents": amount},
                        ],
                    }
                ],
            }
        )


def test_undercharge_claim_validates_batch_size():
    claim = {
        "kind": "undercharge_assessment",
        "customers": [
            {"customer_ref": f"customer_{index:02}", "shortfall_cents": 1500} for index in range(21)
        ],
    }
    with pytest.raises(ValidationError):
        TaskOutcomeSubmission.model_validate({"outcomes": [claim]})
    claim["customers"].pop()
    outcome = TaskOutcomeSubmission.model_validate({"outcomes": [claim]}).outcomes[0]
    assert isinstance(outcome, UnderchargeAssessmentOutcome)
    assert len(outcome.customers) == 20 and outcome.total_shortfall_cents is None
