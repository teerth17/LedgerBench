"""Test reversal requests, derivation, and audit results without PostgreSQL."""

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from ledgerbench.ledger.accounts.models import LedgerAccount
from ledgerbench.ledger.enums import JournalEntryType, JournalTransactionType
from ledgerbench.ledger.exceptions import (
    InvalidJournalPostingError,
    InvalidJournalReversalError,
    InvalidRunPostingStatusError,
    JournalAlreadyReversedError,
    JournalReversalNotAllowedError,
    JournalTransactionNotFoundError,
)
from ledgerbench.ledger.journal.reversal import JournalReversalService
from ledgerbench.ledger.journal.schemas import (
    JournalAuditRecord,
    JournalEntryRead,
    JournalPostingRequest,
    JournalReversalRequest,
    JournalReversalResult,
    JournalTransactionRead,
)
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.models import BenchmarkRun

RUN_ID, ORIGINAL_ID = uuid4(), uuid4()
CREATED = datetime(2026, 1, 1, tzinfo=UTC)
REQUEST = dict(
    run_id=RUN_ID,
    original_transaction_id=ORIGINAL_ID,
    actor_type="human",
    reason="Correct a synthetic entry",
    tool_call_id="test-tool",
    idempotency_key="test-key",
)


@pytest.mark.parametrize(
    "invalid",
    [
        {"run_id": "bad"},
        {"original_transaction_id": "bad"},
        {"actor_type": "robot"},
        {"reason": ""},
        {"reason": "\t \u00a0"},
        {"reason": "a" * 1001},
        {"reason": "a\x00b"},
        {"reason": 2},
        {"amount_cents": 20},
        {"lines": []},
        {"id": ORIGINAL_ID},
        {"transaction_id": ORIGINAL_ID},
        {"created_at": CREATED},
    ],
)
def test_request_rejects_invalid_metadata_and_caller_controlled_posting(invalid):
    with pytest.raises(ValidationError):
        JournalReversalRequest(**(REQUEST | invalid))


def test_reason_is_required_and_may_have_1000_characters():
    with pytest.raises(ValidationError):
        JournalReversalRequest(**{key: value for key, value in REQUEST.items() if key != "reason"})
    request = JournalReversalRequest(**(REQUEST | {"reason": "a" * 1000}))
    assert JournalReversalRequest.model_validate_json(request.model_dump_json()) == request


@pytest.fixture
def configured():
    session = MagicMock(spec=Session)
    with (
        patch("ledgerbench.ledger.journal.service.BenchmarkRunRepository") as runs,
        patch("ledgerbench.ledger.journal.service.LedgerAccountRepository") as accounts,
        patch("ledgerbench.ledger.journal.service.JournalRepository") as writes,
        patch("ledgerbench.ledger.journal.reversal.JournalRepository") as reads,
    ):
        service = JournalReversalService(session)
    runs.return_value.get_for_update.return_value = BenchmarkRun(
        id=RUN_ID, status=RunStatus.INITIALIZING
    )
    accounts.return_value.get_by_ids.side_effect = lambda run_id, ids: [
        LedgerAccount(id=account_id, run_id=run_id, currency="USD") for account_id in ids
    ]
    writes.return_value.add_transaction.side_effect = lambda journal: setattr(
        journal, "created_at", CREATED
    )
    reads.return_value.get_transaction_snapshot.return_value = JournalTransactionRead(
        run_id=RUN_ID,
        id=ORIGINAL_ID,
        transaction_type="fee",
        description="Synthetic original",
        actor_type="system",
        created_at=CREATED,
        sealed=True,
    )
    reads.return_value.get_reversal.return_value = None
    reads.return_value.list_entry_snapshots.return_value = tuple(
        JournalEntryRead(
            id=uuid4(),
            run_id=RUN_ID,
            transaction_id=ORIGINAL_ID,
            account_id=uuid4(),
            entry_type=side,
            amount_cents=cents,
            line_number=number,
        )
        for number, side, cents in [(2, "debit", 9700), (8, "debit", 300), (17, "credit", 10_000)]
    )
    return service, session, runs.return_value, reads.return_value, writes.return_value


def test_compound_reversal_preserves_original_and_correspondence(configured):
    service, session, runs, reads, writes = configured
    original = reads.get_transaction_snapshot.return_value.model_copy(deep=True)
    lines = reads.list_entry_snapshots.return_value
    reads.get_transaction_snapshot.side_effect = lambda *args: (
        runs.get_for_update.assert_called_once_with(RUN_ID) or original
    )

    result = service.reverse(JournalReversalRequest(**REQUEST))

    assert result.original_transaction_id == ORIGINAL_ID
    header = result.reversal.transaction
    assert header.id != original.id and header.sealed
    assert (
        header.reversal_of_transaction_id == ORIGINAL_ID
        and header.reversal_reason == REQUEST["reason"]
    )
    assert (
        header.actor_type == "human"
        and header.tool_call_id == "test-tool"
        and header.idempotency_key == "test-key"
    )
    for line, inverse in zip(lines, result.reversal.entries, strict=True):
        assert (inverse.account_id, inverse.amount_cents, inverse.line_number) == (
            line.account_id,
            line.amount_cents,
            line.line_number,
        )
        assert inverse.entry_type is not line.entry_type
        assert inverse.id != line.id and inverse.transaction_id == header.id
    assert [entry.entry_type for entry in result.reversal.entries] == [
        JournalEntryType.CREDIT,
        JournalEntryType.CREDIT,
        JournalEntryType.DEBIT,
    ]
    assert original == reads.get_transaction_snapshot.return_value
    assert [entry.entry_type.value for entry in lines] == ["debit", "debit", "credit"]
    writes.add_transaction.assert_called_once()
    session.begin_nested.assert_called_once()
    session.commit.assert_not_called()
    session.rollback.assert_not_called()
    assert JournalReversalResult.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize(
    ("case", "error"),
    [
        ("missing", JournalTransactionNotFoundError),
        ("cross_run", JournalTransactionNotFoundError),
        ("unsealed", JournalReversalNotAllowedError),
        ("reversal", JournalReversalNotAllowedError),
        ("duplicate", JournalAlreadyReversedError),
        ("terminal", InvalidRunPostingStatusError),
    ],
)
def test_ineligible_reversal_never_writes(configured, case, error):
    service, _, runs, reads, writes = configured
    original = reads.get_transaction_snapshot.return_value
    request = JournalReversalRequest(**REQUEST)
    if case == "missing":
        reads.get_transaction_snapshot.return_value = None
    elif case == "cross_run":
        request = request.model_copy(update={"run_id": uuid4()})
        reads.get_transaction_snapshot.side_effect = lambda run, _: (
            original if run == RUN_ID else None
        )
    elif case == "unsealed":
        original.sealed = False
    elif case == "reversal":
        original.transaction_type = JournalTransactionType.REVERSAL
    elif case == "duplicate":
        reads.get_reversal.return_value = original
    else:
        runs.get_for_update.return_value.status = RunStatus.COMPLETED
    with pytest.raises(error):
        service.reverse(request)
    writes.add_transaction.assert_not_called()
    if case == "terminal":
        reads.get_transaction_snapshot.assert_not_called()
    else:
        reads.get_transaction_snapshot.assert_called_once_with(request.run_id, ORIGINAL_ID)


def test_revalidation_and_ordinary_posting_cannot_bypass_reversal(configured):
    service, session, _, _, _ = configured
    with pytest.raises(InvalidJournalReversalError, match="^Invalid journal reversal request$"):
        service.reverse(JournalReversalRequest(**REQUEST).model_copy(update={"reason": "\x00"}))
    request = JournalPostingRequest(
        run_id=RUN_ID,
        transaction_type="reversal",
        description="Synthetic",
        actor_type="system",
        lines=[
            dict(account_id=uuid4(), entry_type=side, amount_cents=1)
            for side in ("debit", "credit")
        ],
    )
    with pytest.raises(InvalidJournalPostingError, match="require a reversal request"):
        service._posting.post(request)
    session.begin_nested.assert_not_called()


def test_audit_snapshot_serializes_and_resolves_both_directions(configured):
    service, session, _, reads, _ = configured
    original = reads.get_transaction_snapshot.return_value
    first = service.get_audit_record(RUN_ID, ORIGINAL_ID)
    assert not first.is_reversed and first.reversal is None

    posted = service.reverse(JournalReversalRequest(**REQUEST)).reversal
    reads.get_transaction_snapshot.side_effect = lambda _, journal_id: (
        original if journal_id == ORIGINAL_ID else posted.transaction
    )
    reads.get_reversal.return_value = posted.transaction
    original_entries = reads.list_entry_snapshots.return_value
    reads.list_entry_snapshots.side_effect = lambda _, journal_id: (
        original_entries if journal_id == ORIGINAL_ID else posted.entries
    )
    by_original = service.get_audit_record(RUN_ID, ORIGINAL_ID)
    by_reversal = service.get_audit_record(RUN_ID, posted.transaction.id)
    assert by_original == by_reversal and by_original.is_reversed
    assert by_original.reversal == posted
    assert JournalAuditRecord.model_validate_json(by_original.model_dump_json()) == by_original
    session.commit.assert_not_called()
