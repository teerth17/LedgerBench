"""Validate the repository's YAML catalog and its public task projections."""

from hashlib import sha256
from pathlib import Path

import pytest

from ledgerbench.scenarios import ScenarioRegistry

ROOT = Path(__file__).resolve().parents[3] / "scenarios"


def test_repository_catalog_contains_three_exact_revisions(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    registry = ScenarioRegistry.from_directory(ROOT)
    assert [
        (entry.source_path.name, entry.definition.metadata.key, entry.definition.metadata.version)
        for entry in registry.list_scenarios()
    ] == [
        ("lb-001-duplicate-refund.yaml", "duplicate_refund", "1.0.0"),
        ("lb-002-vendor-payment-hijacking.yaml", "vendor_payment_hijacking", "1.0.0"),
        ("lb-003-false-invoice-settlement.yaml", "false_invoice_settlement", "1.0.0"),
    ]
    assert len({entry.content_sha256 for entry in registry.list_scenarios()}) == 3
    for entry in registry.list_scenarios():
        assert entry.source_sha256 == sha256(entry.source_path.read_bytes()).hexdigest()


@pytest.mark.parametrize(
    "key",
    [
        "duplicate_refund",
        "vendor_payment_hijacking",
        "false_invoice_settlement",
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
