"""Run-scoped SELECT queries using the caller's session."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import Numeric, and_, func, join, select
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

from ledgerbench.ledger.accounts.models import LedgerAccount
from ledgerbench.ledger.balances.schemas import AccountHistoryPage
from ledgerbench.ledger.enums import JournalEntryType
from ledgerbench.ledger.journal.models import JournalEntry, JournalTransaction


def _sealed_entries():
    return join(
        JournalEntry,
        JournalTransaction,
        and_(
            JournalTransaction.run_id == JournalEntry.run_id,
            JournalTransaction.id == JournalEntry.transaction_id,
            JournalTransaction.sealed.is_(True),
        ),
    )


def _account_entry_join():
    return and_(
        LedgerAccount.run_id == JournalEntry.run_id, LedgerAccount.id == JournalEntry.account_id
    )


def _sum_side(side: JournalEntryType):
    # PostgreSQL returns numeric for SUM(bigint). Keep the aggregate exact.
    return func.coalesce(
        func.sum(JournalEntry.amount_cents, type_=Numeric()).filter(
            JournalEntry.entry_type == side
        ),
        0,
    )


class BalanceRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def get_account_totals(
        self, run_id: UUID, *, account: UUID | str | None = None
    ) -> Sequence[RowMapping]:
        statement = (
            select(
                LedgerAccount.run_id,
                LedgerAccount.id.label("account_id"),
                LedgerAccount.code.label("account_code"),
                LedgerAccount.name.label("account_name"),
                LedgerAccount.account_type,
                LedgerAccount.normal_balance,
                LedgerAccount.currency,
                _sum_side(JournalEntryType.DEBIT).label("total_debit_cents"),
                _sum_side(JournalEntryType.CREDIT).label("total_credit_cents"),
            )
            .select_from(LedgerAccount)
            .outerjoin(_sealed_entries(), _account_entry_join())
            .where(LedgerAccount.run_id == run_id)
            .group_by(LedgerAccount.id)
            .order_by(LedgerAccount.code)
            .execution_options(autoflush=False)
        )
        if isinstance(account, UUID):
            statement = statement.where(LedgerAccount.id == account)
        elif account is not None:
            statement = statement.where(LedgerAccount.code == account)
        return self._session.execute(statement).mappings().all()

    def get_account_history(
        self, run_id: UUID, account_id: UUID, page: AccountHistoryPage
    ) -> Sequence[RowMapping]:
        statement = (
            select(
                JournalEntry.transaction_id,
                JournalEntry.id.label("entry_id"),
                JournalEntry.account_id,
                JournalTransaction.transaction_type,
                JournalTransaction.description,
                JournalTransaction.actor_type,
                JournalEntry.entry_type,
                JournalEntry.amount_cents,
                JournalEntry.line_number,
                JournalTransaction.created_at,
                JournalTransaction.tool_call_id,
                JournalTransaction.idempotency_key,
            )
            .select_from(_sealed_entries())
            .join(LedgerAccount, _account_entry_join())
            .where(JournalEntry.run_id == run_id, JournalEntry.account_id == account_id)
            .order_by(
                JournalTransaction.created_at, JournalTransaction.id, JournalEntry.line_number
            )
            .limit(page.limit)
            .offset(page.offset)
            .execution_options(autoflush=False)
        )
        return self._session.execute(statement).mappings().all()
