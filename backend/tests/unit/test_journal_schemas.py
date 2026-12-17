"""Unit checks for journal row schemas and ORM navigation."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ledgerbench.ledger.accounts.models import LedgerAccount
from ledgerbench.ledger.enums import ActorType, JournalEntryType, JournalTransactionType
from ledgerbench.ledger.journal.models import JournalEntry, JournalTransaction
from ledgerbench.ledger.journal.schemas import (
    JournalEntryCreate,
    JournalEntryRead,
    JournalTransactionCreate,
    JournalTransactionRead,
)
from ledgerbench.runs.models import BenchmarkRun

HEADER = {
    "run_id": uuid4(),
    "transaction_type": "invoice",
    "description": "Synthetic invoice",
    "actor_type": "system",
}
LINE = {
    "run_id": HEADER["run_id"],
    "transaction_id": uuid4(),
    "account_id": uuid4(),
    "entry_type": "debit",
    "amount_cents": 1250,
    "line_number": 1,
}


def test_supported_journal_enum_values():
    assert {item.value for item in JournalTransactionType} == {
        "opening_balance",
        "invoice",
        "payment",
        "refund",
        "vendor_payment",
        "chargeback",
        "fee",
        "write_off",
        "adjustment",
        "reversal",
    }
    assert {item.value for item in JournalEntryType} == {"debit", "credit"}
    assert {item.value for item in ActorType} == {"agent", "system", "human"}


def test_header_schema_validates_context_and_preserves_opaque_identifiers():
    header = JournalTransactionCreate(
        **(
            HEADER
            | {
                "run_id": str(HEADER["run_id"]),
                "tool_call_id": " call-42 ",
                "idempotency_key": "x" * 200,
            }
        )
    )
    assert header.run_id == HEADER["run_id"]
    assert header.transaction_type is JournalTransactionType.INVOICE
    assert header.actor_type is ActorType.SYSTEM
    assert header.currency == "USD"
    assert header.tool_call_id == " call-42 "
    assert header.idempotency_key == "x" * 200


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("run_id", "not-a-uuid"),
        ("transaction_type", "unknown"),
        ("actor_type", "unknown"),
        ("currency", "EUR"),
        ("description", ""),
        ("description", " \t\u00a0"),
        ("description", "invalid\x00text"),
        ("tool_call_id", ""),
        ("tool_call_id", "\u2007"),
        ("tool_call_id", "x" * 201),
        ("idempotency_key", "\n\t"),
        ("idempotency_key", "x" * 201),
        ("idempotency_key", 123),
    ],
)
def test_header_schema_rejects_invalid_values(field, value):
    with pytest.raises(ValidationError):
        JournalTransactionCreate(**(HEADER | {field: value}))


def test_entry_schema_accepts_explicit_uuids_and_postgresql_integer_limits():
    line = JournalEntryCreate(
        **(
            LINE
            | {
                "run_id": str(LINE["run_id"]),
                "transaction_id": str(LINE["transaction_id"]),
                "account_id": str(LINE["account_id"]),
                "amount_cents": 2**63 - 1,
                "line_number": 2**31 - 1,
            }
        )
    )
    assert line.run_id == LINE["run_id"]
    assert line.transaction_id == LINE["transaction_id"]
    assert line.account_id == LINE["account_id"]
    assert line.entry_type is JournalEntryType.DEBIT
    assert line.amount_cents == 2**63 - 1
    assert line.line_number == 2**31 - 1


@pytest.mark.parametrize("amount", [0, -1, 1.5, 1.0, True, False, "1.5", "1", Decimal("1"), 2**63])
def test_entry_schema_requires_positive_integer_cents(amount):
    with pytest.raises(ValidationError):
        JournalEntryCreate(**(LINE | {"amount_cents": amount}))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("run_id", "invalid"),
        ("transaction_id", "invalid"),
        ("account_id", "invalid"),
        ("entry_type", "unknown"),
        ("line_number", 0),
        ("line_number", -1),
        ("line_number", True),
        ("line_number", 1.5),
        ("line_number", "2"),
        ("line_number", 2**31),
    ],
)
def test_entry_schema_rejects_invalid_references_or_line_numbers(field, value):
    with pytest.raises(ValidationError):
        JournalEntryCreate(**(LINE | {field: value}))


def test_read_schemas_serialize_orm_rows():
    header = JournalTransaction(
        **JournalTransactionCreate(**HEADER).model_dump(),
        id=uuid4(),
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        sealed=False,
    )
    line = JournalEntry(
        **JournalEntryCreate(**(LINE | {"transaction_id": header.id})).model_dump(),
        id=uuid4(),
    )
    header_data = JournalTransactionRead.model_validate(header).model_dump(mode="json")
    line_data = JournalEntryRead.model_validate(line).model_dump(mode="json")
    assert header_data["id"] == str(header.id)
    assert header_data["created_at"] == "2026-01-01T00:00:00Z"
    assert header_data["transaction_type"] == "invoice"
    assert line_data["transaction_id"] == str(header.id)
    assert line_data["entry_type"] == "debit"
    assert line_data["amount_cents"] == 1250


def test_view_only_navigation_does_not_change_writable_references():
    header = JournalTransaction(**JournalTransactionCreate(**HEADER).model_dump(), id=uuid4())
    line = JournalEntry(**JournalEntryCreate(**(LINE | {"transaction_id": header.id})).model_dump())
    other_run = BenchmarkRun(id=uuid4())
    header.run = other_run
    line.account = LedgerAccount(run_id=other_run.id, id=uuid4())
    line.transaction = JournalTransaction(run_id=other_run.id, id=uuid4())
    header.entries.append(line)

    assert header.run_id == HEADER["run_id"]
    assert line.run_id == HEADER["run_id"]
    assert line.account_id == LINE["account_id"]
    assert line.transaction_id == header.id
