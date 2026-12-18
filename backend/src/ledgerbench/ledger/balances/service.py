"""Derive exact balances and reports without writing to the ledger."""

from uuid import UUID

from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

from ledgerbench.ledger.accounts.repository import LedgerAccountRepository
from ledgerbench.ledger.balances.repository import BalanceRepository
from ledgerbench.ledger.balances.schemas import (
    AccountBalance,
    AccountHistoryPage,
    AccountTransactionHistory,
    AccountTransactionHistoryItem,
    FinancialSummary,
    RunAccountBalances,
    TrialBalance,
    TrialBalanceLine,
)
from ledgerbench.ledger.enums import AccountType, NormalBalance
from ledgerbench.ledger.exceptions import LedgerAccountNotFoundError
from ledgerbench.runs.exceptions import BenchmarkRunNotFoundError
from ledgerbench.runs.repository import BenchmarkRunRepository


def _account_balance(row: RowMapping) -> AccountBalance:
    fields = dict(row)
    # Numeric aggregates are integral because the underlying amounts are integer cents.
    debits = int(fields.pop("total_debit_cents"))
    credits = int(fields.pop("total_credit_cents"))
    net = debits - credits
    return AccountBalance(
        **fields,
        total_debit_cents=debits,
        total_credit_cents=credits,
        net_debit_cents=net,
        balance_cents=net if fields["normal_balance"] == NormalBalance.DEBIT else -net,
    )


class LedgerBalanceService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._runs = BenchmarkRunRepository(session)
        self._accounts = LedgerAccountRepository(session)
        self._balances = BalanceRepository(session)

    def _require_run(self, run_id: UUID) -> None:
        with self._session.no_autoflush:
            if self._runs.get(run_id) is None:
                raise BenchmarkRunNotFoundError(run_id)

    def _get_account_balance(self, run_id: UUID, account: UUID | str) -> AccountBalance:
        self._require_run(run_id)
        rows = self._balances.get_account_totals(run_id, account=account)
        if not rows:
            raise LedgerAccountNotFoundError(run_id, account)
        return _account_balance(rows[0])

    def get_account_balance(self, run_id: UUID, account_id: UUID) -> AccountBalance:
        return self._get_account_balance(run_id, account_id)

    def get_account_balance_by_code(self, run_id: UUID, account_code: str) -> AccountBalance:
        return self._get_account_balance(run_id, account_code)

    def get_run_balances(self, run_id: UUID) -> RunAccountBalances:
        self._require_run(run_id)
        return RunAccountBalances(
            run_id=run_id,
            accounts=tuple(
                _account_balance(row) for row in self._balances.get_account_totals(run_id)
            ),
        )

    def get_trial_balance(self, run_id: UUID) -> TrialBalance:
        accounts = self.get_run_balances(run_id).accounts
        lines = tuple(
            TrialBalanceLine(
                account_id=account.account_id,
                account_code=account.account_code,
                account_name=account.account_name,
                debit_balance_cents=max(account.net_debit_cents, 0),
                credit_balance_cents=max(-account.net_debit_cents, 0),
            )
            for account in accounts
        )
        debits = sum(line.debit_balance_cents for line in lines)
        credits = sum(line.credit_balance_cents for line in lines)
        return TrialBalance(
            run_id=run_id,
            lines=lines,
            total_debit_balance_cents=debits,
            total_credit_balance_cents=credits,
            total_posted_debit_cents=sum(account.total_debit_cents for account in accounts),
            total_posted_credit_cents=sum(account.total_credit_cents for account in accounts),
            difference_cents=debits - credits,
            is_balanced=debits == credits,
        )

    def get_financial_summary(self, run_id: UUID) -> FinancialSummary:
        totals = dict.fromkeys(AccountType, 0)
        for account in self.get_run_balances(run_id).accounts:
            totals[account.account_type] += account.balance_cents
        assets = totals[AccountType.ASSET]
        liabilities = totals[AccountType.LIABILITY]
        equity = totals[AccountType.EQUITY]
        revenue = totals[AccountType.REVENUE]
        expenses = totals[AccountType.EXPENSE]
        difference = assets + expenses - liabilities - equity - revenue
        return FinancialSummary(
            run_id=run_id,
            assets_cents=assets,
            liabilities_cents=liabilities,
            equity_cents=equity,
            revenue_cents=revenue,
            expenses_cents=expenses,
            net_income_cents=revenue - expenses,
            accounting_equation_difference_cents=difference,
            accounting_equation_balanced=difference == 0,
        )

    def get_account_history(
        self, run_id: UUID, account_id: UUID, *, limit: int = 50, offset: int = 0
    ) -> AccountTransactionHistory:
        page = AccountHistoryPage(limit=limit, offset=offset)
        self._require_run(run_id)
        with self._session.no_autoflush:
            if self._accounts.get(run_id, account_id) is None:
                raise LedgerAccountNotFoundError(run_id, account_id)
        return AccountTransactionHistory(
            run_id=run_id,
            account_id=account_id,
            limit=page.limit,
            offset=page.offset,
            items=tuple(
                AccountTransactionHistoryItem.model_validate(row)
                for row in self._balances.get_account_history(run_id, account_id, page)
            ),
        )
