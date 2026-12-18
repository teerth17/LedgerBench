"""Validate and seal balanced journals within a caller-owned transaction."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from ledgerbench.ledger.accounts.repository import LedgerAccountRepository
from ledgerbench.ledger.enums import JournalTransactionType
from ledgerbench.ledger.exceptions import (
    InvalidJournalAccountError,
    InvalidJournalPostingError,
    InvalidRunPostingStatusError,
    JournalAlreadyReversedError,
)
from ledgerbench.ledger.journal.models import (
    REVERSAL_UNIQUE_CONSTRAINT,
    JournalEntry,
    JournalTransaction,
)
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


@dataclass(frozen=True)
class _PreparedPosting:
    request: JournalPostingRequest
    line_numbers: Sequence[int]
    reversal_of_transaction_id: UUID | None = None
    reversal_reason: str | None = None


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
        if request.transaction_type is JournalTransactionType.REVERSAL:
            raise InvalidJournalPostingError("Journal reversals require a reversal request")
        validate_balance(request.lines)
        return self._post(
            request.run_id,
            lambda: _PreparedPosting(request, range(1, len(request.lines) + 1)),
        )

    def _post(self, run_id: UUID, prepare: Callable[[], _PreparedPosting]) -> JournalPostingResult:
        """Prepare and write a posting under the run lock inside the same savepoint."""
        try:
            savepoint = self._session.begin_nested()
        except DBAPIError:
            raise InvalidJournalPostingError("Could not establish the posting savepoint") from None

        original_id = None
        try:
            with savepoint:
                run = self._runs.get_for_update(run_id)
                if run is None:
                    raise BenchmarkRunNotFoundError(run_id)
                if run.status not in (RunStatus.INITIALIZING, RunStatus.RUNNING):
                    raise InvalidRunPostingStatusError(run_id, run.status)

                posting = prepare()
                request = posting.request
                original_id = posting.reversal_of_transaction_id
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
                    reversal_of_transaction_id=original_id,
                    reversal_reason=posting.reversal_reason,
                )
                entries = [
                    JournalEntry(
                        id=uuid4(),
                        run_id=request.run_id,
                        transaction_id=transaction.id,
                        line_number=number,
                        **line.model_dump(),
                    )
                    for number, line in zip(posting.line_numbers, request.lines, strict=True)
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
        except DBAPIError as error:
            diagnostic = getattr(error.orig, "diag", None)
            if (
                original_id is not None
                and getattr(error.orig, "sqlstate", None) == "23505"
                and getattr(diagnostic, "constraint_name", None) == REVERSAL_UNIQUE_CONSTRAINT
            ):
                raise JournalAlreadyReversedError(original_id) from None
            raise InvalidJournalPostingError("Database rejected the journal posting") from None
