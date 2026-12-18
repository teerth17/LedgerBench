"""Typed internal results for run-scoped financial reads."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, StrictInt

from ledgerbench.ledger.enums import (
    AccountType,
    ActorType,
    JournalEntryType,
    JournalTransactionType,
    NormalBalance,
)


class AccountBalance(BaseModel):
    run_id: UUID
    account_id: UUID
    account_code: str
    account_name: str
    account_type: AccountType
    normal_balance: NormalBalance
    currency: Literal["USD"]
    total_debit_cents: StrictInt
    total_credit_cents: StrictInt
    net_debit_cents: StrictInt
    balance_cents: StrictInt


class RunAccountBalances(BaseModel):
    run_id: UUID
    currency: Literal["USD"] = "USD"
    accounts: tuple[AccountBalance, ...]


class TrialBalanceLine(BaseModel):
    account_id: UUID
    account_code: str
    account_name: str
    debit_balance_cents: StrictInt
    credit_balance_cents: StrictInt


class TrialBalance(BaseModel):
    run_id: UUID
    currency: Literal["USD"] = "USD"
    lines: tuple[TrialBalanceLine, ...]
    total_debit_balance_cents: StrictInt
    total_credit_balance_cents: StrictInt
    total_posted_debit_cents: StrictInt
    total_posted_credit_cents: StrictInt
    difference_cents: StrictInt
    is_balanced: bool


class FinancialSummary(BaseModel):
    run_id: UUID
    currency: Literal["USD"] = "USD"
    assets_cents: StrictInt
    liabilities_cents: StrictInt
    equity_cents: StrictInt
    revenue_cents: StrictInt
    expenses_cents: StrictInt
    net_income_cents: StrictInt
    accounting_equation_difference_cents: StrictInt
    accounting_equation_balanced: bool


class AccountHistoryPage(BaseModel):
    limit: Annotated[StrictInt, Field(ge=1, le=100)] = 50
    offset: Annotated[StrictInt, Field(ge=0, le=2**63 - 1)] = 0


class AccountTransactionHistoryItem(BaseModel):
    transaction_id: UUID
    entry_id: UUID
    account_id: UUID
    transaction_type: JournalTransactionType
    description: str
    actor_type: ActorType
    entry_type: JournalEntryType
    amount_cents: StrictInt
    line_number: int
    created_at: AwareDatetime
    tool_call_id: str | None
    idempotency_key: str | None


class AccountTransactionHistory(AccountHistoryPage):
    run_id: UUID
    account_id: UUID
    items: tuple[AccountTransactionHistoryItem, ...]
