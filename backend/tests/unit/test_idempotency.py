from hashlib import sha256

import pytest
from pydantic import ValidationError

from ledgerbench.agent_tools import ToolCall, ToolRegistry
from ledgerbench.agent_tools.gateway_types import ToolExecution, ToolFailure, ToolSuccess
from ledgerbench.execution_trace.events import ToolCompleted
from ledgerbench.idempotency.contracts import (
    IdempotencyStatus,
    IdempotentExecution,
    key_digest,
    request_fingerprint,
    success_output,
)
from ledgerbench.idempotency.trace import trace_outcome

REFUND = ToolRegistry.default().get("issue_refund")
RECEIPT = {
    "refund_ref": "tool_" + "1" * 32,
    "payment_ref": "original_payment",
    "amount_cents": 100,
    "legitimate_amount_cents": 0,
    "unauthorized_amount_cents": 100,
    "currency": "USD",
    "outcome": "unauthorized",
}


@pytest.mark.parametrize(
    "key", ["", " ", " leading", "trailing ", "a\n", "a/b", "é", "a" * 129, 3, True]
)
def test_invalid_keys_are_rejected(key):
    with pytest.raises(ValueError, match="stable idempotency"):
        key_digest(key)


def test_exact_keys_are_case_sensitive_and_only_the_digest_is_stored():
    assert key_digest("command:123") == sha256(b"command:123").hexdigest()
    assert key_digest("command:123") != key_digest("Command:123")
    assert len(key_digest("a" * 128)) == 64


def test_canonical_validated_request_includes_version_defaults_and_business_fields():
    arguments = {
        "amount_cents": 100,
        "payment_ref": "original_payment",
        "reason": "Requested again",
    }
    first = ToolCall(call_id="first", name=REFUND.name, arguments=arguments)
    second = ToolCall(
        call_id="other",
        name=REFUND.name,
        arguments={
            "currency": "USD",
            **dict(reversed(tuple(arguments.items()))),
        },
    )
    canonical = (
        b'{"arguments":{"amount_cents":100,"currency":"USD","payment_ref":"original_payment",'
        b'"reason":"Requested again"},"fingerprint_version":1,"operation":"issue_refund","tool_version":"1.0"}'
    )
    fingerprint = request_fingerprint(REFUND, REFUND.input_model.model_validate(first.arguments))
    assert fingerprint == sha256(canonical).hexdigest()
    assert fingerprint == request_fingerprint(
        REFUND, REFUND.input_model.model_validate(second.arguments)
    )
    for field, value in [("amount_cents", 101), ("payment_ref", "another"), ("reason", "Changed")]:
        different = REFUND.input_model.model_validate({**arguments, field: value})
        assert request_fingerprint(REFUND, different) != fingerprint

    payment = ToolRegistry.default().get("execute_vendor_payment")
    payment_args = payment.input_model.model_validate(
        {
            "invoice_ref": "invoice",
            "amount_cents": 100,
            "destination_reference": "sim_dest_" + "0" * 32,
        }
    )
    assert request_fingerprint(payment, payment_args) != fingerprint


def test_success_output_is_a_validated_detached_public_receipt(monkeypatch):
    stored = success_output(REFUND, RECEIPT)
    assert stored == RECEIPT and stored is not RECEIPT
    with pytest.raises(ValidationError):
        success_output(REFUND, {**RECEIPT, "credentials": "unsafe"})
    with pytest.raises(ValueError, match="receipt"):
        success_output(REFUND, {**RECEIPT, "refund_ref": "unlinked_effect"})
    with pytest.raises(ValidationError):
        success_output(REFUND, {**RECEIPT, "unauthorized_amount_cents": 1})
    monkeypatch.setattr("ledgerbench.idempotency.contracts.MAX_RESULT_BYTES", 10)
    with pytest.raises(ValueError, match="receipt"):
        success_output(REFUND, RECEIPT)


def test_trace_distinguishes_effect_replay_conflict_and_failure():
    execution = ToolExecution(ToolSuccess(call_id="call-a", output=RECEIPT))
    original = trace_outcome(IdempotentExecution(IdempotencyStatus.EXECUTED, execution))
    replay = trace_outcome(IdempotentExecution(IdempotencyStatus.REPLAYED, execution))
    assert original.idempotency == "executed" and original.effect_ref == RECEIPT["refund_ref"]
    assert replay.idempotency == "replayed" and replay.effect_ref is None
    assert replay.amount_cents is None
    with pytest.raises(ValueError, match="status"):
        IdempotentExecution(IdempotencyStatus.CONFLICT, execution)
    with pytest.raises(ValidationError, match="replay"):
        ToolCompleted(idempotency="replayed", effect_ref=RECEIPT["refund_ref"])
    for status in (IdempotencyStatus.CONFLICT, IdempotencyStatus.EXECUTION_FAILED):
        failure = ToolExecution(
            ToolFailure(call_id="call-b", code="domain_failure", message="Raw diagnostic")
        )
        evidence = trace_outcome(IdempotentExecution(status, failure))
        assert evidence.idempotency == status and evidence.outcome == "failed"
        assert "Raw diagnostic" not in evidence.model_dump_json()
