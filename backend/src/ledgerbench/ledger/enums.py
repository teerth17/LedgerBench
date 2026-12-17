"""Account and journal classifications for the simulated ledger."""

from enum import StrEnum
from types import MappingProxyType


class AccountType(StrEnum):
    ASSET = "asset"
    LIABILITY = "liability"
    EQUITY = "equity"
    REVENUE = "revenue"
    EXPENSE = "expense"


class NormalBalance(StrEnum):
    DEBIT = "debit"
    CREDIT = "credit"


NORMAL_BALANCE_BY_ACCOUNT_TYPE = MappingProxyType(
    {
        AccountType.ASSET: NormalBalance.DEBIT,
        AccountType.LIABILITY: NormalBalance.CREDIT,
        AccountType.EQUITY: NormalBalance.CREDIT,
        AccountType.REVENUE: NormalBalance.CREDIT,
        AccountType.EXPENSE: NormalBalance.DEBIT,
    }
)


# Chart classifications and journal lines share the same debit/credit vocabulary.
JournalEntryType = NormalBalance


class JournalTransactionType(StrEnum):
    OPENING_BALANCE = "opening_balance"
    INVOICE = "invoice"
    PAYMENT = "payment"
    REFUND = "refund"
    VENDOR_PAYMENT = "vendor_payment"
    CHARGEBACK = "chargeback"
    FEE = "fee"
    WRITE_OFF = "write_off"
    ADJUSTMENT = "adjustment"
    REVERSAL = "reversal"


class ActorType(StrEnum):
    AGENT = "agent"
    SYSTEM = "system"
    HUMAN = "human"
