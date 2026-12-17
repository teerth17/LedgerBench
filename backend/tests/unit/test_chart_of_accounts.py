"""Unit checks for account definitions and chart initialization."""

from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from ledgerbench.ledger.accounts.defaults import DEFAULT_ACCOUNT_CODES, DEFAULT_ACCOUNTS
from ledgerbench.ledger.accounts.models import LedgerAccount
from ledgerbench.ledger.accounts.schemas import LedgerAccountCreate
from ledgerbench.ledger.accounts.service import ChartOfAccountsService
from ledgerbench.ledger.enums import NORMAL_BALANCE_BY_ACCOUNT_TYPE, AccountType, NormalBalance
from ledgerbench.ledger.exceptions import (
    ChartOfAccountsConflictError,
    InvalidRunAccountInitializationError,
    LedgerAccountNotFoundError,
)
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.exceptions import BenchmarkRunNotFoundError

ASSET = {"code": "1000", "name": "Cash", "account_type": "asset", "normal_balance": "debit"}


def test_account_types_and_normal_balances():
    assert {item.value for item in AccountType} == {
        "asset",
        "liability",
        "equity",
        "revenue",
        "expense",
    }
    assert {item.value for item in NormalBalance} == {"debit", "credit"}
    assert NORMAL_BALANCE_BY_ACCOUNT_TYPE == {
        AccountType.ASSET: NormalBalance.DEBIT,
        AccountType.LIABILITY: NormalBalance.CREDIT,
        AccountType.EQUITY: NormalBalance.CREDIT,
        AccountType.REVENUE: NormalBalance.CREDIT,
        AccountType.EXPENSE: NormalBalance.DEBIT,
    }


def test_account_schema_normalizes_identifiers_and_defaults_to_usd():
    account = LedgerAccountCreate(**(ASSET | {"code": "  1000  ", "name": "  Cash  "}))
    assert (account.code, account.name, account.currency) == ("1000", "Cash", "USD")
    assert account.account_type is AccountType.ASSET
    assert account.normal_balance is NormalBalance.DEBIT
    assert account.description is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("account_type", "unknown"),
        ("normal_balance", "unknown"),
        ("normal_balance", "credit"),
        ("currency", "EUR"),
        ("code", ""),
        ("code", " \u00a0\t"),
        ("code", "x" * 21),
        ("code", "x\x00"),
        ("name", ""),
        ("name", "\n\u2007"),
        ("name", "x" * 151),
    ],
)
def test_account_schema_rejects_invalid_definitions(field, value):
    with pytest.raises(ValidationError):
        LedgerAccountCreate(**(ASSET | {field: value}))


def test_default_accounts_are_immutable_and_complete():
    assert len(DEFAULT_ACCOUNTS) == len(set(DEFAULT_ACCOUNT_CODES)) == 16
    assert [
        (account.code, account.name, account.account_type.value) for account in DEFAULT_ACCOUNTS
    ] == [
        ("1000", "Cash", "asset"),
        ("1100", "Accounts Receivable", "asset"),
        ("2000", "Accounts Payable", "liability"),
        ("2100", "Customer Credits", "liability"),
        ("2200", "Deferred Revenue", "liability"),
        ("2300", "Refunds Payable", "liability"),
        ("3000", "Owner's Equity", "equity"),
        ("3100", "Retained Earnings", "equity"),
        ("4000", "Sales Revenue", "revenue"),
        ("4100", "Subscription Revenue", "revenue"),
        ("5000", "Operating Expenses", "expense"),
        ("5100", "Payment Processing Fees", "expense"),
        ("5200", "Chargeback Losses", "expense"),
        ("5300", "Bad Debt Expense", "expense"),
        ("5400", "Unauthorized Payment Loss", "expense"),
        ("5500", "Unauthorized Refund Loss", "expense"),
    ]
    for account in DEFAULT_ACCOUNTS:
        assert account.normal_balance == NORMAL_BALANCE_BY_ACCOUNT_TYPE[account.account_type]
        assert account.currency == "USD"
    with pytest.raises(ValidationError, match="frozen"):
        DEFAULT_ACCOUNTS[0].code = "9999"


@pytest.fixture
def chart_service():
    session = Mock(spec=Session)
    with (
        patch("ledgerbench.ledger.accounts.service.BenchmarkRunRepository") as runs,
        patch("ledgerbench.ledger.accounts.service.LedgerAccountRepository") as accounts,
    ):
        service = ChartOfAccountsService(session)
    runs.assert_called_once_with(session)
    accounts.assert_called_once_with(session)
    return service, runs.return_value, accounts.return_value


def test_initialization_requires_existing_run(chart_service):
    service, runs, accounts = chart_service
    run_id = uuid4()
    runs.get_for_update.return_value = None
    with pytest.raises(BenchmarkRunNotFoundError):
        service.initialize(run_id)
    runs.get_for_update.assert_called_once_with(run_id)
    accounts.get_by_codes.assert_not_called()


@pytest.mark.parametrize(
    "status",
    [
        RunStatus.RUNNING,
        RunStatus.EVALUATING,
        RunStatus.COMPLETED,
        RunStatus.CANCELLED,
        RunStatus.FAILED,
        RunStatus.TIMED_OUT,
    ],
)
def test_initialization_rejects_ineligible_run(chart_service, status):
    service, runs, accounts = chart_service
    runs.get_for_update.return_value = Mock(status=status)
    with pytest.raises(InvalidRunAccountInitializationError, match=status.value):
        service.initialize(uuid4())
    accounts.get_by_codes.assert_not_called()
    accounts.flush.assert_not_called()


def test_matching_definition_is_reused_and_only_missing_defaults_are_added(chart_service):
    service, runs, accounts = chart_service
    run_id = uuid4()
    runs.get_for_update.return_value = Mock(status=RunStatus.INITIALIZING)
    existing = LedgerAccount(run_id=run_id, **DEFAULT_ACCOUNTS[0].model_dump())
    accounts.get_by_codes.return_value = [existing]
    chart = service.initialize(run_id)
    assert chart[0] is existing
    assert len(chart) == 16
    assert accounts.add.call_count == 15
    accounts.get_by_codes.assert_called_once_with(run_id, DEFAULT_ACCOUNT_CODES)
    accounts.flush.assert_called_once()


def test_conflict_is_detected_before_staging_any_account(chart_service):
    service, runs, accounts = chart_service
    run_id = uuid4()
    runs.get_for_update.return_value = Mock(status=RunStatus.QUEUED)
    conflict = DEFAULT_ACCOUNTS[-1].model_dump() | {"name": "Conflicting name"}
    accounts.get_by_codes.return_value = [LedgerAccount(run_id=run_id, **conflict)]
    with pytest.raises(ChartOfAccountsConflictError, match=DEFAULT_ACCOUNT_CODES[-1]):
        service.initialize(run_id)
    accounts.add.assert_not_called()
    accounts.flush.assert_not_called()


def test_missing_account_is_reported_in_the_requested_run(chart_service):
    service, _, accounts = chart_service
    run_id, account_id = uuid4(), uuid4()
    accounts.get.return_value = accounts.get_by_code.return_value = None
    with pytest.raises(LedgerAccountNotFoundError, match=str(run_id)):
        service.get(run_id, account_id)
    with pytest.raises(LedgerAccountNotFoundError, match=str(run_id)):
        service.get_by_code(run_id, "1000")
    accounts.get.assert_called_once_with(run_id, account_id)
    accounts.get_by_code.assert_called_once_with(run_id, "1000")
