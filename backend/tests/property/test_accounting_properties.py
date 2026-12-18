"""Generated validation and reporting properties without a database."""

from decimal import Decimal
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from pydantic import ValidationError
from sqlalchemy.orm import Session
from support.ledger_reference import ACCOUNT_KINDS, DEBIT_NORMAL, ReferenceRun
from support.ledger_strategies import (
    BALANCED,
    BOUNDARIES,
    INVALID_AMOUNTS,
    MAX_CENTS,
    UNBALANCED,
    Posting,
    pair,
)

from ledgerbench.ledger.balances.service import LedgerBalanceService
from ledgerbench.ledger.exceptions import UnbalancedJournalTransactionError
from ledgerbench.ledger.journal.schemas import JournalPostingLine, JournalPostingRequest
from ledgerbench.ledger.journal.validation import validate_balance

pytestmark = pytest.mark.property
RUN_ID = UUID(int=1)
ACCOUNTS = {code: UUID(int=i) for i, code in enumerate(ACCOUNT_KINDS, 2)}


@given(BALANCED)
def test_valid_journal_is_accepted(posting):
    request = posting.request(RUN_ID, ACCOUNTS)
    validate_balance(request.lines)
    assert tuple(line.amount_cents for line in request.lines) == tuple(
        line.cents for line in posting.lines
    )


@given(UNBALANCED)
def test_unbalanced_journal_is_rejected(posting):
    with pytest.raises(UnbalancedJournalTransactionError):
        validate_balance(posting.request(RUN_ID, ACCOUNTS).lines)


@given(INVALID_AMOUNTS)
@example(True)
@example(1.0)
@example(1.5)
@example(MAX_CENTS + 1)
def test_invalid_monetary_inputs_are_rejected(cents):
    with pytest.raises(ValidationError):
        JournalPostingLine(account_id=ACCOUNTS["1000"], entry_type="debit", amount_cents=cents)


@given(
    BALANCED,
    st.one_of(st.just("EUR"), st.sampled_from(("usd", "GBP", ""))),
    st.sampled_from(("left", "DEBIT", "", "reverse")),
)
def test_unsupported_currency_and_directions_are_rejected(posting, currency, direction):
    request = posting.request(RUN_ID, ACCOUNTS)
    with pytest.raises(ValidationError):
        JournalPostingRequest.model_validate(request.model_dump() | {"currency": currency})
    with pytest.raises(ValidationError):
        JournalPostingLine.model_validate(request.lines[0].model_dump() | {"entry_type": direction})


@pytest.mark.parametrize("cents", BOUNDARIES)
def test_explicit_entry_boundaries(cents):
    request = Posting(pair(cents, "1000", "3000")).request(RUN_ID, ACCOUNTS)
    validate_balance(request.lines)
    assert request.lines[0].amount_cents == request.lines[1].amount_cents == cents


def report_service(activity):
    """Provide aggregate-shaped rows to real report code without opening any connection."""
    session = MagicMock(spec=Session)
    session.execute.return_value.mappings.return_value.all.return_value = [
        dict(
            run_id=RUN_ID,
            account_id=ACCOUNTS[code],
            account_code=code,
            account_name=code,
            account_type=kind,
            normal_balance="debit" if kind in DEBIT_NORMAL else "credit",
            currency="USD",
            total_debit_cents=Decimal(
                sum(
                    line.cents for line in activity if line.account == code and line.side == "debit"
                )
            ),
            total_credit_cents=Decimal(
                sum(
                    line.cents
                    for line in activity
                    if line.account == code and line.side == "credit"
                )
            ),
        )
        for code, kind in ACCOUNT_KINDS.items()
    ]
    return LedgerBalanceService(session)


@given(history=st.lists(BALANCED, min_size=1, max_size=10), data=st.data())
def test_generated_reports_match_reference_and_are_order_independent(history, data):
    reference = ReferenceRun()
    for index, posting in enumerate(history, 1):
        reference.record(UUID(int=index), posting.lines)
    lines = tuple(line for posting in history for line in posting.lines)
    permuted = data.draw(st.permutations(lines), label="accounting input order")
    service = report_service(lines)

    balances = service.get_run_balances(RUN_ID)
    assert {account.account_code: account.balance_cents for account in balances.accounts} == (
        reference.balances()
    )
    assert balances == report_service(permuted).get_run_balances(RUN_ID)
    trial = service.get_trial_balance(RUN_ID)
    assert (
        trial.total_debit_balance_cents,
        trial.total_credit_balance_cents,
        trial.total_posted_debit_cents,
        trial.total_posted_credit_cents,
    ) == reference.trial_totals()
    assert trial.is_balanced and trial.difference_cents == 0
    summary = service.get_financial_summary(RUN_ID)
    assert (
        summary.assets_cents,
        summary.liabilities_cents,
        summary.equity_cents,
        summary.revenue_cents,
        summary.expenses_cents,
    ) == tuple(reference.categories().values())
    assert (
        summary.accounting_equation_balanced and summary.accounting_equation_difference_cents == 0
    )


@given(extra=st.integers(1, MAX_CENTS))
@example(extra=2)
def test_aggregates_beyond_bigint_retain_exact_cents(extra):
    lines = (*pair(MAX_CENTS, "1000", "4000"), *pair(extra, "1000", "4000"))
    service = report_service(lines)
    reported = {
        account.account_code: account for account in service.get_run_balances(RUN_ID).accounts
    }
    assert reported["1000"].balance_cents == MAX_CENTS + extra
    assert reported["4000"].balance_cents == MAX_CENTS + extra
    assert reported["4000"].net_debit_cents == -(MAX_CENTS + extra)
