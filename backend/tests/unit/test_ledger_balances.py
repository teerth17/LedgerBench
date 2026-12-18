"""Test financial report arithmetic and service validation without PostgreSQL."""

from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from ledgerbench.ledger.balances.schemas import AccountBalance
from ledgerbench.ledger.balances.service import LedgerBalanceService
from ledgerbench.ledger.enums import NORMAL_BALANCE_BY_ACCOUNT_TYPE, AccountType
from ledgerbench.ledger.exceptions import LedgerAccountNotFoundError
from ledgerbench.runs.exceptions import BenchmarkRunNotFoundError

RUN_ID = uuid4()


def account_row(code, account_type, debits, credits):
    return {
        "run_id": RUN_ID,
        "account_id": uuid4(),
        "account_code": code,
        "account_name": code,
        "account_type": account_type,
        "normal_balance": NORMAL_BALANCE_BY_ACCOUNT_TYPE[account_type],
        "currency": "USD",
        "total_debit_cents": Decimal(debits),
        "total_credit_cents": Decimal(credits),
    }


@pytest.fixture
def session():
    return MagicMock(spec=Session)


@pytest.mark.parametrize(
    ("kind", "debits", "credits", "balance"),
    [
        (AccountType.ASSET, 9700 + 300, 601, 9399),
        (AccountType.LIABILITY, 300, 500, 200),
        (AccountType.ASSET, 0, 0, 0),
        (AccountType.ASSET, 1, 2, -1),
        (AccountType.LIABILITY, 4, 2, -2),
        (AccountType.ASSET, (2**63 - 1) * 3, 1, (2**63 - 1) * 3 - 1),
    ],
)
def test_account_balance_and_serialization(session, kind, debits, credits, balance):
    row = account_row("1000", kind, debits, credits)
    session.execute.return_value.mappings.return_value.all.return_value = [row]

    result = LedgerBalanceService(session).get_account_balance(RUN_ID, row["account_id"])

    assert (result.total_debit_cents, result.total_credit_cents) == (debits, credits)
    assert result.net_debit_cents == debits - credits
    assert result.balance_cents == balance
    assert type(result.balance_cents) is int
    assert AccountBalance.model_validate_json(result.model_dump_json()) == result
    session.flush.assert_not_called()
    session.commit.assert_not_called()
    session.rollback.assert_not_called()


@pytest.mark.parametrize("credit", [700, 699])
def test_trial_balance_classifies_by_net_and_detects_imbalance(session, credit):
    session.execute.return_value.mappings.return_value.all.return_value = [
        account_row("1000", AccountType.ASSET, 800, 100),
        account_row("1100", AccountType.ASSET, 200, 200),
        account_row("2000", AccountType.LIABILITY, 0, credit),
    ]

    result = LedgerBalanceService(session).get_trial_balance(RUN_ID)

    assert [(line.debit_balance_cents, line.credit_balance_cents) for line in result.lines] == [
        (700, 0),
        (0, 0),
        (0, credit),
    ]
    assert (result.total_debit_balance_cents, result.total_credit_balance_cents) == (700, credit)
    assert (result.total_posted_debit_cents, result.total_posted_credit_cents) == (
        1000,
        300 + credit,
    )
    assert result.difference_cents == 700 - credit
    assert result.is_balanced is (credit == 700)
    session.execute.assert_called_once()


@pytest.mark.parametrize(
    ("cash", "revenue", "income", "difference"),
    [(130, 70, 30, 0), (80, 20, -20, 0), (70, 20, -20, -10)],
)
def test_financial_summary(session, cash, revenue, income, difference):
    session.execute.return_value.mappings.return_value.all.return_value = [
        account_row("1000", AccountType.ASSET, cash, 0),
        account_row("2000", AccountType.LIABILITY, 10, 0),
        account_row("3000", AccountType.EQUITY, 0, 110),
        account_row("4000", AccountType.REVENUE, 0, revenue),
        account_row("5000", AccountType.EXPENSE, 40, 0),
    ]

    result = LedgerBalanceService(session).get_financial_summary(RUN_ID)

    assert (result.assets_cents, result.liabilities_cents, result.equity_cents) == (cash, -10, 110)
    assert (result.revenue_cents, result.expenses_cents, result.net_income_cents) == (
        revenue,
        40,
        income,
    )
    assert result.accounting_equation_difference_cents == difference
    assert result.accounting_equation_balanced is (difference == 0)
    session.execute.assert_called_once()


def test_missing_run_rejected_before_financial_query(session):
    session.get.return_value = None
    with pytest.raises(BenchmarkRunNotFoundError):
        LedgerBalanceService(session).get_run_balances(RUN_ID)
    session.execute.assert_not_called()


def test_missing_account_rejected_by_id_code_and_history(session):
    session.execute.return_value.mappings.return_value.all.return_value = []
    session.scalars.return_value.one_or_none.return_value = None
    service = LedgerBalanceService(session)

    with pytest.raises(LedgerAccountNotFoundError):
        service.get_account_balance(RUN_ID, uuid4())
    with pytest.raises(LedgerAccountNotFoundError):
        service.get_account_balance_by_code(RUN_ID, "missing")
    with pytest.raises(LedgerAccountNotFoundError):
        service.get_account_history(RUN_ID, uuid4())


def test_foreign_account_lookup_is_scoped_to_requested_run(session):
    foreign_account = account_row("1000", AccountType.ASSET, 80, 0)
    requested_run = uuid4()

    def execute(statement):
        values = statement.compile().params.values()
        assert requested_run in values
        assert foreign_account["account_id"] in values
        assert foreign_account["run_id"] not in values
        return MagicMock(**{"mappings.return_value.all.return_value": []})

    session.execute.side_effect = execute
    with pytest.raises(LedgerAccountNotFoundError):
        LedgerBalanceService(session).get_account_balance(
            requested_run, foreign_account["account_id"]
        )


@pytest.mark.parametrize(
    "page",
    [
        {"limit": 0},
        {"limit": 101},
        {"limit": True},
        {"limit": "7"},
        {"offset": -1},
        {"offset": 1.5},
        {"offset": 2**63},
    ],
)
def test_invalid_pagination_never_queries(session, page):
    with pytest.raises(ValidationError):
        LedgerBalanceService(session).get_account_history(RUN_ID, uuid4(), **page)
    session.get.assert_not_called()
    session.execute.assert_not_called()
