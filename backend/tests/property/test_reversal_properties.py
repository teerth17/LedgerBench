"""Exercise production reversal preparation and posting against generated originals."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from hypothesis import given
from sqlalchemy.orm import Session
from support.ledger_reference import ACCOUNT_KINDS, Line, ReferenceRun
from support.ledger_strategies import BALANCED

from ledgerbench.ledger.journal.reversal import JournalReversalService
from ledgerbench.ledger.journal.schemas import (
    JournalEntryRead,
    JournalReversalRequest,
    JournalTransactionRead,
)
from ledgerbench.runs.enums import RunStatus

pytestmark = pytest.mark.property


@given(BALANCED)
def test_generated_reversal_inverts_each_line_and_cancels_net_effect(posting):
    run_id, original_id = UUID(int=1), UUID(int=2)
    accounts = {code: UUID(int=i) for i, code in enumerate(ACCOUNT_KINDS, 3)}
    codes = {value: key for key, value in accounts.items()}
    created_at = datetime(2026, 1, 1, tzinfo=UTC)
    request = posting.request(run_id, accounts)
    original = JournalTransactionRead(
        **request.model_dump(exclude={"lines"}), id=original_id, sealed=True, created_at=created_at
    )
    entries = tuple(
        JournalEntryRead(
            **line.model_dump(),
            run_id=run_id,
            transaction_id=original_id,
            line_number=number * 3,
            id=UUID(int=100 + number),
        )
        for number, line in enumerate(request.lines, 1)
    )
    session = MagicMock(spec=Session)
    service = JournalReversalService(session)
    service._journals = MagicMock()
    service._journals.get_transaction_snapshot.return_value = original
    service._journals.list_entry_snapshots.return_value = entries
    service._journals.get_reversal.return_value = None
    service._posting._runs = MagicMock()
    service._posting._runs.get_for_update.return_value = SimpleNamespace(status=RunStatus.RUNNING)
    service._posting._accounts = MagicMock()
    service._posting._accounts.get_by_ids.side_effect = lambda run, ids: [
        SimpleNamespace(id=key, run_id=run, currency="USD") for key in ids
    ]
    service._posting._journals = MagicMock()
    service._posting._journals.add_transaction.side_effect = lambda header: setattr(
        header, "created_at", created_at
    )

    result = service.reverse(
        JournalReversalRequest(
            run_id=run_id,
            original_transaction_id=original_id,
            reason="Synthetic correction",
            actor_type="human",
        )
    ).reversal
    reference = ReferenceRun()
    reference.record(original_id, posting.lines)
    reference.reverse(original_id, result.transaction.id)
    observed = ReferenceRun()
    observed.record(original_id, posting.lines)
    observed.record(
        result.transaction.id,
        tuple(
            Line(codes[line.account_id], line.entry_type.value, line.amount_cents)
            for line in result.entries
        ),
    )
    assert observed.transactions == reference.transactions
    assert [line.line_number for line in result.entries] == [line.line_number for line in entries]
    assert result.transaction.reversal_of_transaction_id == original_id
    assert all(balance == 0 for balance in observed.balances().values())
    assert observed.trial_totals() == reference.trial_totals()
    session.commit.assert_not_called()
