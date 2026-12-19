"""Test simulator registration inputs without a database."""

from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from ledgerbench.simulator.models import DestinationVerificationStatus, PartyStatus
from ledgerbench.simulator.schemas import (
    CustomerCreate,
    VendorCreate,
    VendorPaymentDestinationCreate,
)
from ledgerbench.simulator.service import CustomerService


@pytest.mark.parametrize(
    ("schema", "key"), [(CustomerCreate, "customer_code"), (VendorCreate, "vendor_code")]
)
def test_party_schema_normalizes_text_and_defaults(schema, key):
    record = schema(**{key: " A-1 "}, name=" Example ", email=" user@example.test ")
    assert getattr(record, key) == "A-1"
    assert record.name == "Example"
    assert record.email == "user@example.test"
    assert record.status is PartyStatus.ACTIVE
    assert schema(**{key: "A"}, name="Example", status="inactive").status is PartyStatus.INACTIVE


@pytest.mark.parametrize(
    "changes",
    [
        {"customer_code": " \t\u00a0"},
        {"customer_code": "a" * 51},
        {"name": " \t"},
        {"name": "a" * 201},
        {"name": "bad\x00value"},
        {"email": "wrong"},
        {"email": ""},
        {"email": "a \u00a0@example.test"},
        {"email": "a" * 250 + "@example.test"},
        {"email": True},
        {"status": "disabled"},
        {"run_id": uuid4()},
        {"id": uuid4()},
    ],
)
def test_invalid_party_registration(changes):
    with pytest.raises(ValidationError):
        CustomerCreate(**(dict(customer_code="C1", name="Example") | changes))


@pytest.mark.parametrize(
    "changes",
    [
        {"destination_reference": ""},
        {"destination_reference": "sim_dest_" + "1" * 33},
        {"destination_reference": "sim_dest_" + "F" * 32},
        {"destination_reference": "sim_dest_" + "a" * 32 + "\n"},
        {"destination_reference": "destination@example.test"},
        {"verification_status": "pending"},
        {"is_active": 1},
        {"bank_details": "unexpected"},
        {"vendor_id": uuid4()},
    ],
)
def test_destination_accepts_only_expected_synthetic_metadata(changes):
    with pytest.raises(ValidationError):
        VendorPaymentDestinationCreate(
            **(dict(destination_reference=f"sim_dest_{uuid4().hex}") | changes)
        )


def test_destination_defaults_and_explicit_verification():
    reference = f"sim_dest_{uuid4().hex}"
    default = VendorPaymentDestinationCreate(destination_reference=reference)
    verified = VendorPaymentDestinationCreate(
        destination_reference=reference, verification_status="verified", is_active=False
    )
    assert (
        default.verification_status is DestinationVerificationStatus.UNVERIFIED
        and default.is_active
    )
    assert (
        verified.verification_status is DestinationVerificationStatus.VERIFIED
        and not verified.is_active
    )


def test_service_revalidates_copied_input_before_opening_a_savepoint():
    session = MagicMock(spec=Session)
    request = CustomerCreate(customer_code="C1", name="Synthetic").model_copy(update={"name": ""})
    with pytest.raises(ValidationError):
        CustomerService(session).create(uuid4(), request)
    session.begin_nested.assert_not_called()
