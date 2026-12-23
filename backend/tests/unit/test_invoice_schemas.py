"""Validate invoice terms and fixed-date overdue behavior without PostgreSQL."""

from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ledgerbench.simulator.invoices.models import InvoiceStatus
from ledgerbench.simulator.invoices.schemas import (
    InvoiceCreate,
    InvoiceQuery,
    InvoiceRead,
    InvoiceSettlement,
)

INVOICE_DATE = date(2026, 1, 1)
DUE_DATE = date(2026, 1, 5)
TERMS = dict(
    invoice_number=" INV-1 ",
    invoice_type="receivable",
    customer_id=uuid4(),
    description=" Synthetic invoice ",
    amount_cents=100,
    invoice_date=INVOICE_DATE,
    due_date=DUE_DATE,
)


@pytest.mark.parametrize("amount", [1, 2**63 - 1])
def test_strict_valid_amount_and_normalized_terms(amount):
    draft = InvoiceCreate(**(TERMS | {"amount_cents": amount}))
    assert draft.invoice_number == "INV-1" and draft.description == "Synthetic invoice"
    assert draft.amount_cents == amount and draft.currency == "USD"
    assert InvoiceCreate.model_validate_json(draft.model_dump_json()) == draft


@pytest.mark.parametrize(
    "changes",
    [
        {"amount_cents": 0},
        {"amount_cents": -1},
        {"amount_cents": True},
        {"amount_cents": 1.0},
        {"amount_cents": 1.5},
        {"amount_cents": "100"},
        {"amount_cents": 2**63},
        {"invoice_number": "x" * 51},
        {"invoice_number": " \u00a0\t"},
        {"description": "  "},
        {"description": "bad\x00value"},
        {"invoice_type": "payment"},
        {"currency": "EUR"},
        {"vendor_id": uuid4()},
        {"customer_id": None},
        {"customer_id": "invalid"},
        {"invoice_type": "payable"},
        {"due_date": date(2025, 12, 31)},
        {"invoice_date": datetime(2026, 1, 1, tzinfo=UTC)},
        {"status": "open"},
        {"journal_transaction_id": uuid4()},
    ],
)
def test_invalid_draft_inputs(changes):
    with pytest.raises(ValidationError):
        InvoiceCreate(**(TERMS | changes))


@pytest.mark.parametrize(
    "changes",
    [
        {"limit": 0},
        {"limit": 101},
        {"limit": True},
        {"offset": -1},
        {"offset": 2**63},
        {"status": "cancelled"},
    ],
)
def test_invoice_queries_are_bounded(changes):
    with pytest.raises(ValidationError):
        InvoiceQuery(**changes)


def test_overdue_requires_an_open_invoice_and_a_date_after_due_date():
    draft = InvoiceRead(
        **TERMS,
        id=uuid4(),
        run_id=uuid4(),
        status="draft",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        issued_at=None,
        journal_transaction_id=None,
    )
    opened = InvoiceRead.model_validate(
        draft.model_dump()
        | {
            "status": "open",
            "issued_at": draft.created_at,
            "journal_transaction_id": uuid4(),
        }
    )
    assert not draft.is_overdue(date(2026, 1, 6))
    assert not opened.is_overdue(INVOICE_DATE)
    assert not opened.is_overdue(DUE_DATE)
    assert opened.is_overdue(date(2026, 1, 6))
    assert opened.model_copy(update={"status": InvoiceStatus.PARTIALLY_PAID}).is_overdue(
        date(2026, 1, 6)
    )
    assert not opened.model_copy(update={"status": InvoiceStatus.PAID}).is_overdue(date(2026, 1, 6))


@pytest.mark.parametrize(
    ("settled", "outstanding", "status"),
    [(101, -1, "paid"), (40, 60, "open"), (40, 60, "draft"), (40, 0, "paid")],
)
def test_inconsistent_settlement_is_rejected(settled, outstanding, status):
    with pytest.raises(ValidationError):
        InvoiceSettlement(
            run_id=uuid4(),
            invoice_id=uuid4(),
            invoice_amount_cents=100,
            currency="USD",
            settled_amount_cents=settled,
            outstanding_amount_cents=outstanding,
            misdirected_amount_cents=0,
            status=status,
        )
