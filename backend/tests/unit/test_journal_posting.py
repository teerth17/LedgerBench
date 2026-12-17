"""Unit coverage for complete journal requests and caller-owned posting."""

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from ledgerbench.ledger.accounts.models import LedgerAccount
from ledgerbench.ledger.exceptions import (
    InvalidJournalAccountError,
    InvalidJournalPostingError,
    InvalidRunPostingStatusError,
    UnbalancedJournalTransactionError,
)
from ledgerbench.ledger.journal.schemas import JournalPostingRequest
from ledgerbench.ledger.journal.service import JournalPostingService
from ledgerbench.ledger.journal.validation import validate_balance
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.exceptions import BenchmarkRunNotFoundError
from ledgerbench.runs.models import BenchmarkRun

RUN = uuid4()
ACCOUNTS = (uuid4(), uuid4(), uuid4())
HEADER = dict(
    run_id=RUN, transaction_type="opening_balance", description="Synthetic", actor_type="system"
)


def posting(*lines):
    return JournalPostingRequest(
        **HEADER,
        lines=[
            {"account_id": account, "entry_type": side, "amount_cents": amount}
            for account, (side, amount) in zip(ACCOUNTS, lines, strict=False)
        ],
    )


def simple():
    return posting(("debit", 100), ("credit", 100))


@pytest.mark.parametrize("lines", [(), (("debit", 100),)])
def test_requires_two_lines(lines):
    with pytest.raises(ValidationError):
        posting(*lines)


@pytest.mark.parametrize("amount", [0, -1, True, False, 1.0, 1.5, "1", "1.5", 2**63])
def test_posting_lines_require_positive_strict_bigint_cents(amount):
    with pytest.raises(ValidationError):
        posting(("debit", amount), ("credit", 100))


@pytest.mark.parametrize("field", ["id", "transaction_id", "created_at", "sealed"])
def test_request_rejects_persistence_managed_fields(field):
    with pytest.raises(ValidationError):
        JournalPostingRequest(**(simple().model_dump() | {field: "not allowed"}))


@pytest.mark.parametrize(
    "lines",
    [
        (("debit", 100), ("debit", 100)),
        (("credit", 100), ("credit", 100)),
        (("debit", 40_000), ("credit", 35_000)),
    ],
)
def test_balance_validation_rejects_missing_side_or_unequal_totals(lines):
    with pytest.raises(UnbalancedJournalTransactionError):
        validate_balance(posting(*lines).lines)


@pytest.fixture
def configured_service():
    session = MagicMock(spec=Session)
    with (
        patch("ledgerbench.ledger.journal.service.BenchmarkRunRepository") as runs,
        patch("ledgerbench.ledger.journal.service.LedgerAccountRepository") as accounts,
        patch("ledgerbench.ledger.journal.service.JournalRepository") as journals,
    ):
        service = JournalPostingService(session)
    runs.return_value.get_for_update.return_value = BenchmarkRun(
        id=RUN, status=RunStatus.INITIALIZING
    )
    accounts.return_value.get_by_ids.side_effect = lambda run_id, ids: [
        LedgerAccount(id=account_id, run_id=run_id, currency="USD") for account_id in ids
    ]
    journals.return_value.add_transaction.side_effect = lambda transaction: setattr(
        transaction, "created_at", datetime(2026, 1, 1, tzinfo=UTC)
    )
    return service, session, runs.return_value, accounts.return_value, journals.return_value


@pytest.mark.parametrize(
    "lines",
    [
        (("debit", 100), ("credit", 100)),
        (("debit", 9_700), ("debit", 300), ("credit", 10_000)),
    ],
)
def test_posting_seals_in_input_order_without_committing(configured_service, lines):
    service, session, runs, accounts, journals = configured_service
    result = service.post(posting(*lines))
    assert result.transaction.sealed
    assert [line.line_number for line in result.entries] == list(range(1, len(lines) + 1))
    assert [(line.entry_type.value, line.amount_cents) for line in result.entries] == list(lines)
    assert len({line.id for line in result.entries}) == len(lines)
    assert {line.transaction_id for line in result.entries} == {result.transaction.id}
    runs.get_for_update.assert_called_once_with(RUN)
    accounts.get_by_ids.assert_called_once_with(RUN, set(ACCOUNTS[: len(lines)]))
    assert [call[0] for call in journals.method_calls] == [
        "add_transaction",
        "flush",
        "add_entries",
        "flush",
        "flush",
    ]
    session.begin_nested.assert_called_once()
    session.commit.assert_not_called()
    session.rollback.assert_not_called()


def test_invalid_copied_request_is_revalidated_and_sanitized(configured_service):
    service, session, *_ = configured_service
    malformed = simple().model_copy(update={"description": "private\x00details"})
    with pytest.raises(InvalidJournalPostingError, match="^Invalid journal posting request$"):
        service.post(malformed)
    session.begin_nested.assert_not_called()


def test_unbalanced_posting_does_not_open_savepoint(configured_service):
    service, session, *_ = configured_service
    with pytest.raises(UnbalancedJournalTransactionError):
        service.post(posting(("debit", 100), ("credit", 50)))
    session.begin_nested.assert_not_called()


def test_missing_run_is_rejected(configured_service):
    service, _, runs, _, journals = configured_service
    runs.get_for_update.return_value = None
    with pytest.raises(BenchmarkRunNotFoundError):
        service.post(simple())
    journals.add_transaction.assert_not_called()


@pytest.mark.parametrize("status", set(RunStatus) - {RunStatus.INITIALIZING, RunStatus.RUNNING})
def test_ineligible_run_is_rejected(configured_service, status):
    service, _, runs, _, journals = configured_service
    runs.get_for_update.return_value.status = status
    with pytest.raises(InvalidRunPostingStatusError, match=status.value):
        service.post(simple())
    journals.add_transaction.assert_not_called()


@pytest.mark.parametrize("case", ["missing", "cross_run", "currency"])
def test_posting_rejects_unavailable_accounts(configured_service, case):
    service, _, _, accounts, journals = configured_service
    accounts.get_by_ids.side_effect = None
    found = [LedgerAccount(id=account, run_id=RUN, currency="USD") for account in ACCOUNTS[:2]]
    if case == "missing":
        found.pop()
    elif case == "cross_run":
        found[0].run_id = uuid4()
    else:
        found[0].currency = "EUR"
    accounts.get_by_ids.return_value = found

    with pytest.raises(InvalidJournalAccountError):
        service.post(simple())
    journals.add_transaction.assert_not_called()
