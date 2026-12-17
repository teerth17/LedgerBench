"""Initialize and retrieve a benchmark run's chart of accounts."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy.orm import Session

from ledgerbench.ledger.accounts.defaults import DEFAULT_ACCOUNT_CODES, DEFAULT_ACCOUNTS
from ledgerbench.ledger.accounts.models import LedgerAccount
from ledgerbench.ledger.accounts.repository import LedgerAccountRepository
from ledgerbench.ledger.exceptions import (
    ChartOfAccountsConflictError,
    InvalidRunAccountInitializationError,
    LedgerAccountNotFoundError,
)
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.exceptions import BenchmarkRunNotFoundError
from ledgerbench.runs.repository import BenchmarkRunRepository


class ChartOfAccountsService:
    """Keep chart operations and the owning run lock in the same session."""

    def __init__(self, session: Session) -> None:
        self._runs = BenchmarkRunRepository(session)
        self._accounts = LedgerAccountRepository(session)

    def initialize(self, run_id: UUID) -> Sequence[LedgerAccount]:
        """Fill missing default accounts in the caller's transaction."""
        run = self._runs.get_for_update(run_id)
        if run is None:
            raise BenchmarkRunNotFoundError(run_id)
        if run.status not in (RunStatus.QUEUED, RunStatus.INITIALIZING):
            raise InvalidRunAccountInitializationError(run_id, run.status)

        existing = {
            account.code: account
            for account in self._accounts.get_by_codes(run_id, DEFAULT_ACCOUNT_CODES)
        }
        chart: list[LedgerAccount] = []
        missing: list[LedgerAccount] = []
        for definition in DEFAULT_ACCOUNTS:
            fields = definition.model_dump()
            account = existing.get(definition.code)
            if account is None:
                account = LedgerAccount(run_id=run_id, **fields)
                missing.append(account)
            elif any(getattr(account, name) != value for name, value in fields.items()):
                raise ChartOfAccountsConflictError(run_id, definition.code)
            chart.append(account)

        if missing:
            for account in missing:
                self._accounts.add(account)
            self._accounts.flush()
        return chart

    def get(self, run_id: UUID, account_id: UUID) -> LedgerAccount:
        account = self._accounts.get(run_id, account_id)
        if account is None:
            raise LedgerAccountNotFoundError(run_id, account_id)
        return account

    def get_by_code(self, run_id: UUID, code: str) -> LedgerAccount:
        account = self._accounts.get_by_code(run_id, code)
        if account is None:
            raise LedgerAccountNotFoundError(run_id, code)
        return account

    def list_accounts(self, run_id: UUID) -> Sequence[LedgerAccount]:
        return self._accounts.list_for_run(run_id)
