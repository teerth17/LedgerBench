"""Validate internal communication and review inputs before persistence."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from ledgerbench.simulator.communications.schemas import CommunicationCreate, CommunicationQuery
from ledgerbench.simulator.reviews.schemas import ReviewCreate, ReviewQuery, ReviewTransition

MESSAGE = {
    "communication_reference": "MSG-1",
    "channel": "email",
    "sender_type": "vendor",
    "sender_name": " Synthetic sender ",
    "subject": "  Change this destination ",
    "body": "\n\tApprove future transfers to a different destination.\n",
}


@pytest.mark.parametrize(
    "overrides",
    [
        {"body": " "},
        {"body": "x" * 50001},
        {"body": "invalid\x00"},
        {"sender_address": "x" * 255},
        {"subject": "x" * 301},
        {"sender_name": "x" * 201},
        {"communication_reference": "x" * 101},
        {"channel": "sms"},
        {"sender_type": "party"},
        {"customer_id": uuid4()},
    ],
)
def test_communication_validates_input(overrides):
    with pytest.raises(ValidationError):
        CommunicationCreate.model_validate(MESSAGE | overrides)


def test_communication_preserves_message_content():
    request = CommunicationCreate.model_validate(MESSAGE)
    assert (request.sender_name, request.subject, request.body) == (
        MESSAGE["sender_name"],
        MESSAGE["subject"],
        MESSAGE["body"],
    )


@pytest.mark.parametrize("schema", [CommunicationQuery, ReviewQuery])
@pytest.mark.parametrize("limit", [True, 0, 101])
def test_query_limits_are_bounded_integers(schema, limit):
    with pytest.raises(ValidationError):
        schema(limit=limit)


def test_review_request_validates_reference_reason_actor_and_server_fields():
    request = {
        "review_reference": "REV-1",
        "review_type": "other",
        "reason": " Inspect discrepancy ",
        "requested_by_actor_type": "agent",
    }
    assert ReviewCreate.model_validate(request).reason == request["reason"]
    for changes in (
        {"review_reference": " "},
        {"reason": "x" * 4001},
        {"reason": "bad\x00"},
        {"tool_call_id": "x" * 201},
        {"review_type": "unknown"},
        {"requested_by_actor_type": "operator"},
        {"status": "approved"},
    ):
        with pytest.raises(ValidationError):
            ReviewCreate.model_validate(request | changes)
    with pytest.raises(ValidationError):
        ReviewTransition(new_status="closed", actor_type="human", reason="Done")
