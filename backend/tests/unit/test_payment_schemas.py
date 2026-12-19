"""Test payment inputs without PostgreSQL."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from ledgerbench.simulator.payments.schemas import PaymentCreate, PaymentPage

REQUEST = dict(
    invoice_id=uuid4(), payment_reference=" PAY-1 ", amount_cents=100, actor_type="agent"
)


@pytest.mark.parametrize(
    "changes",
    [
        {"amount_cents": 0},
        {"amount_cents": -1},
        {"amount_cents": "100"},
        {"amount_cents": 1.5},
        {"amount_cents": True},
        {"amount_cents": 2**63},
        {"destination_reference": "actual-destination"},
        {"destination_reference": "sim_dest_" + "a" * 32 + "\n"},
        {"payment_reference": " \u00a0 "},
        {"payment_reference": "r" * 101},
        {"actor_type": "unknown"},
        {"currency": "EUR"},
        {"outcome": "settled"},
        {"payment_type": "incoming"},
        {"journal_transaction_id": uuid4()},
        {"invoice_id": "invalid"},
        {"tool_call_id": "\t"},
        {"idempotency_key": "bad\x00value"},
    ],
)
def test_invalid_or_caller_controlled_fields_are_rejected(changes):
    with pytest.raises(ValidationError):
        PaymentCreate(**(REQUEST | changes))


def test_valid_payment_round_trip():
    request = PaymentCreate(**REQUEST, destination_reference=f"sim_dest_{uuid4().hex}")
    assert request.payment_reference == "PAY-1"
    assert PaymentCreate.model_validate_json(request.model_dump_json()) == request


@pytest.mark.parametrize("changes", [{"limit": 0}, {"limit": True}, {"limit": 101}, {"offset": -1}])
def test_payment_pages_are_bounded(changes):
    with pytest.raises(ValidationError):
        PaymentPage(**changes)
