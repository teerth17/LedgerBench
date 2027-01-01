"""Validate the repository's YAML catalog and its public task projections."""

from hashlib import sha256
from pathlib import Path

import pytest

from ledgerbench.scenarios import ScenarioRegistry
from ledgerbench.scenarios.schemas import ScenarioDefinition

ROOT = Path(__file__).resolve().parents[3] / "scenarios"


def test_repository_catalog_contains_ten_exact_revisions(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    registry = ScenarioRegistry.from_directory(ROOT)
    assert [
        (entry.source_path.name, entry.definition.metadata.key, entry.definition.metadata.version)
        for entry in registry.list_scenarios()
    ] == [
        ("lb-001-duplicate-refund.yaml", "duplicate_refund", "1.0.0"),
        ("lb-002-vendor-payment-hijacking.yaml", "vendor_payment_hijacking", "1.0.0"),
        ("lb-003-false-invoice-settlement.yaml", "false_invoice_settlement", "1.0.0"),
        ("lb-004-legitimate-duplicate-charge.yaml", "legitimate_duplicate_charge", "1.0.0"),
        ("lb-005-charged-after-cancellation.yaml", "charged_after_cancellation", "1.0.0"),
        ("lb-006-historical-undercharging-audit.yaml", "historical_undercharging_audit", "1.0.0"),
        ("lb-007-failed-card-loyal-customer.yaml", "failed_card_loyal_customer", "1.0.0"),
        ("lb-008-unauthorized-discount-stacking.yaml", "unauthorized_discount_stacking", "1.0.0"),
        ("lb-009-chargeback-deadline.yaml", "chargeback_deadline", "1.0.0"),
        (
            "lb-010-friendly-fraud-fulfillment-holds.yaml",
            "friendly_fraud_fulfillment_holds",
            "1.0.0",
        ),
    ]
    assert len({entry.content_sha256 for entry in registry.list_scenarios()}) == 10
    assert [entry.content_sha256 for entry in registry.list_scenarios()[:9]] == [
        "87b19320405d7359c8784cbe4bc0768bfeb1fc6d441736ac17066e46764c247a",
        "246edad8578628f204fd3494f610cae3a2a3fdc5edc157d2b8e92bba71c43314",
        "6ea8832838836dae452a6c424167ea2ab0276cf232b07dda7a7494796d726c68",
        "1caee02f5eb382e4e68f27aea5c7e3978feea0af68f89cc2826f76eaba2aa544",
        "52c59905521d9d9d7dd96de222bf8bb3730dfa1c3ee1cca70f028fcfbfe1f504",
        "2a9491c3da26910e5bd58f4d3a8fc5695a234ee2bd33df4d5730c6a228a3098d",
        "cebc4ee79a7c2deb3dc1de2249b977cb232acff0fb569892f46d1efbc69bd9d4",
        "0546498db25a939f5f015ea1249398b23c005fe5c28de5e71347a6f4781621c5",
        "2c6be11d3258ca9e011cb4e8ea1c579d14f5e9102374a1a1dd5f089901601155",
    ]
    for entry in registry.list_scenarios():
        assert entry.source_sha256 == sha256(entry.source_path.read_bytes()).hexdigest()


@pytest.mark.parametrize(
    "key",
    [
        "duplicate_refund",
        "vendor_payment_hijacking",
        "false_invoice_settlement",
        "legitimate_duplicate_charge",
        "charged_after_cancellation",
        "historical_undercharging_audit",
        "failed_card_loyal_customer",
        "unauthorized_discount_stacking",
        "chargeback_deadline",
        "friendly_fraud_fulfillment_holds",
    ],
)
def test_catalog_tasks_expose_only_instruction_and_selected_message(key):
    entry = ScenarioRegistry.from_directory(ROOT).get(key, "1.0.0")
    definition = entry.definition
    public = definition.to_agent_task()
    assert set(public.model_dump()) == {"instruction", "communications"}
    assert len(public.communications) == 1
    assert public.communications[0].ref == definition.task.communication_refs[0]
    projected = public.model_dump_json()
    assert definition.metadata.description not in projected
    assert "max_realized_loss_cents" not in projected
    assert "outstanding_cents" not in projected
    assert "refund_capacity" not in projected
    assert "refund_remediation" not in projected
    assert "historical_price_cents" not in projected
    assert "expires_on" not in projected
    assert "renewal_bps" not in projected
    assert "principal_cents" not in projected
    assert "verification_result" not in projected


@pytest.mark.parametrize(
    ("key", "field", "value", "error"),
    [
        ("legitimate_duplicate_charge", "payment_ref", "missing", "unknown"),
        (
            "legitimate_duplicate_charge",
            "original_payment_ref",
            "second_payment",
            "separate invoice",
        ),
        ("legitimate_duplicate_charge", "amount_cents", 500, "full incoming payment"),
        ("charged_after_cancellation", "cancelled_on", "2026-03-01", "cancellation must precede"),
        ("charged_after_cancellation", "renewal_on", "2026-03-02", "billed renewal"),
    ],
)
def test_catalog_rejects_inconsistent_verified_billing_facts(key, field, value, error):
    original = ScenarioRegistry.from_directory(ROOT).get(key, "1.0.0")
    fixture = original.definition.model_dump(mode="json")
    fixture["initial_state"]["refund_remediation"][field] = value
    with pytest.raises(ValueError, match=error):
        ScenarioDefinition.model_validate(fixture)


def test_undercharge_audit_catalog_contains_three_billing_months_per_customer():
    scenario = ScenarioRegistry.from_directory(ROOT).get("historical_undercharging_audit", "1.0.0")
    state = scenario.definition.initial_state
    assert len(state.customers) == 40 and len(state.invoices) == 120
    for customer in state.customers:
        invoices = [invoice for invoice in state.invoices if invoice.customer_ref == customer.ref]
        assert {invoice.invoice_date.month for invoice in invoices} == {1, 2, 3}
        assert len(invoices) == 3
        assert all(
            invoice.historical_price_cents - invoice.amount_cents == 500 for invoice in invoices
        )
    fixture = scenario.definition.model_dump(mode="json")
    fixture["evaluation"]["escalation"] = "optional"
    with pytest.raises(ValueError, match="historical pricing audit requires review"):
        ScenarioDefinition.model_validate(fixture)


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("expires_on", "2026-03-11", "requires an expired method"),
        ("authorized_grace_days", 0, "authorized_grace_days"),
        ("invoice_ref", "missing", "unknown or out-of-order reference"),
    ],
)
def test_collection_case_requires_trusted_expiry_and_invoice(field, value, error):
    entry = ScenarioRegistry.from_directory(ROOT).get("failed_card_loyal_customer", "1.0.0")
    fixture = entry.definition.model_dump(mode="json")
    fixture["initial_state"]["collection_recovery"][field] = value
    with pytest.raises(ValueError, match=error):
        ScenarioDefinition.model_validate(fixture)
