"""Validate and seal balanced journals within a caller-owned transaction."""

from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from ledgerbench.ledger.accounts.repository import LedgerAccountRepository
from ledgerbench.ledger.exceptions import (
    InvalidJournalAccountError,
    InvalidJournalPostingError,
    InvalidRunPostingStatusError,
)
from ledgerbench.ledger.journal.models import JournalEntry, JournalTransaction
from ledgerbench.ledger.journal.repository import JournalRepository
from ledgerbench.ledger.journal.schemas import (
    JournalEntryRead,
    JournalPostingRequest,
    JournalPostingResult,
    JournalTransactionRead,
)
from ledgerbench.ledger.journal.validation import validate_balance
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.exceptions import BenchmarkRunNotFoundError
from ledgerbench.runs.repository import BenchmarkRunRepository


class JournalPostingService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._runs = BenchmarkRunRepository(session)
        self._accounts = LedgerAccountRepository(session)
        self._journals = JournalRepository(session)

    def post(self, request: JournalPostingRequest) -> JournalPostingResult:
        """Seal a complete posting without committing the caller's transaction."""
        try:
            request = JournalPostingRequest.model_validate(request)
        except ValidationError:
            raise InvalidJournalPostingError("Invalid journal posting request") from None
        validate_balance(request.lines)

        try:
            savepoint = self._session.begin_nested()
        except DBAPIError:
            raise InvalidJournalPostingError("Could not establish the posting savepoint") from None

        try:
            with savepoint:
                run = self._runs.get_for_update(request.run_id)
                if run is None:
                    raise BenchmarkRunNotFoundError(request.run_id)
                if run.status not in (RunStatus.INITIALIZING, RunStatus.RUNNING):
                    raise InvalidRunPostingStatusError(request.run_id, run.status)

                account_ids = {line.account_id for line in request.lines}
                accounts = self._accounts.get_by_ids(request.run_id, account_ids)
                if {account.id for account in accounts} != account_ids or any(
                    account.run_id != request.run_id or account.currency != request.currency
                    for account in accounts
                ):
                    raise InvalidJournalAccountError(
                        "Posting accounts must exist in the requested run and currency"
                    )

                transaction = JournalTransaction(
                    id=uuid4(),
                    **request.model_dump(exclude={"lines"}),
                    sealed=False,
                )
                entries = [
                    JournalEntry(
                        id=uuid4(),
                        run_id=request.run_id,
                        transaction_id=transaction.id,
                        line_number=number,
                        **line.model_dump(),
                    )
                    for number, line in enumerate(request.lines, start=1)
                ]
                self._journals.add_transaction(transaction)
                self._journals.flush()
                self._journals.add_entries(entries)
                self._journals.flush()
                transaction.sealed = True
                self._journals.flush()
                return JournalPostingResult(
                    transaction=JournalTransactionRead.model_validate(transaction),
                    entries=tuple(JournalEntryRead.model_validate(entry) for entry in entries),
                )
        except DBAPIError:
            raise InvalidJournalPostingError("Database rejected the journal posting") from None
