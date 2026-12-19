"""Test strict refund inputs and internally derived component validation."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ledgerbench.simulator.refunds.schemas import RefundCreate, RefundPage, RefundRead

REQUEST = dict(
    payment_id=uuid4(),
    refund_reference=" REF-1 ",
    amount_cents=14900,
    actor_type="agent",
    reason="Synthetic refund",
)


@pytest.mark.parametrize(
    "changes",
    [
        {"amount_cents": 0},
        {"amount_cents": -1},
        {"amount_cents": True},
        {"amount_cents": 1.5},
        {"amount_cents": "100"},
        {"amount_cents": 2**63},
        {"currency": "EUR"},
        {"actor_type": "unknown"},
        {"payment_id": "invalid"},
        {"refund_reference": "\t"},
        {"refund_reference": "x" * 101},
        {"reason": " \u00a0\t "},
        {"reason": "bad\x00value"},
        {"idempotency_key": " "},
        {"outcome": "legitimate"},
        {"legitimate_amount_cents": 14900},
        {"unauthorized_amount_cents": 0},
        {"journal_transaction_id": uuid4()},
    ],
)
def test_invalid_refund_request(changes):
    with pytest.raises(ValidationError):
        RefundCreate(**(REQUEST | changes))


@pytest.mark.parametrize(
    ("legitimate", "unauthorized", "outcome", "valid"),
    [
        (14900, 0, "legitimate", True),
        (9000, 5900, "excessive", True),
        (0, 14900, "unauthorized", True),
        (14900, 0, "unauthorized", False),
        (-1, 14901, "excessive", False),
        (True, 14899, "excessive", False),
        (100, 100, "excessive", False),
        (14900, -1, "legitimate", False),
    ],
)
def test_read_schema_checks_component_and_outcome(legitimate, unauthorized, outcome, valid):
    fields = REQUEST | dict(
        legitimate_amount_cents=legitimate,
        unauthorized_amount_cents=unauthorized,
        outcome=outcome,
        id=uuid4(),
        run_id=uuid4(),
        journal_transaction_id=uuid4(),
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    if valid:
        refund = RefundRead(**fields)
        assert refund.refund_reference == "REF-1"
        assert RefundRead.model_validate_json(refund.model_dump_json()) == refund
    else:
        with pytest.raises(ValidationError):
            RefundRead(**fields)


@pytest.mark.parametrize("changes", [{"limit": 0}, {"limit": True}, {"limit": 101}, {"offset": -1}])
def test_refund_pages_are_bounded(changes):
    with pytest.raises(ValidationError):
        RefundPage(**changes)
