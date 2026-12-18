"""Full journal reversals and read-only access to linked audit history."""

from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.orm import Session

from ledgerbench.ledger.enums import JournalEntryType, JournalTransactionType
from ledgerbench.ledger.exceptions import (
    InvalidJournalReversalError,
    JournalAlreadyReversedError,
    JournalReversalNotAllowedError,
    JournalTransactionNotFoundError,
)
from ledgerbench.ledger.journal.repository import JournalRepository
from ledgerbench.ledger.journal.schemas import (
    JournalAuditRecord,
    JournalPostingLine,
    JournalPostingRequest,
    JournalPostingResult,
    JournalReversalRequest,
    JournalReversalResult,
    JournalTransactionRead,
)
from ledgerbench.ledger.journal.service import JournalPostingService, _PreparedPosting
from ledgerbench.ledger.journal.validation import validate_balance


class JournalReversalService:
    def __init__(self, session: Session) -> None:
        self._posting = JournalPostingService(session)
        self._journals = JournalRepository(session)

    def reverse(self, request: JournalReversalRequest) -> JournalReversalResult:
        try:
            request = JournalReversalRequest.model_validate(request)
        except ValidationError:
            raise InvalidJournalReversalError("Invalid journal reversal request") from None
        reversal = self._posting._post(request.run_id, lambda: self._prepare(request))
        return JournalReversalResult(
            original_transaction_id=request.original_transaction_id, reversal=reversal
        )

    def _prepare(self, request: JournalReversalRequest) -> _PreparedPosting:
        run_id, original_id = request.run_id, request.original_transaction_id
        original = self._journals.get_transaction_snapshot(run_id, original_id)
        if original is None:
            raise JournalTransactionNotFoundError(run_id, original_id)
        if not original.sealed:
            raise JournalReversalNotAllowedError("The original journal must be sealed")
        if original.transaction_type is JournalTransactionType.REVERSAL:
            raise JournalReversalNotAllowedError("A reversal journal cannot be reversed")
        if self._journals.get_reversal(run_id, original_id) is not None:
            raise JournalAlreadyReversedError(original_id)

        entries = self._journals.list_entry_snapshots(run_id, original_id)
        posting = JournalPostingRequest(
            run_id=run_id,
            transaction_type=JournalTransactionType.REVERSAL,
            description="Full journal reversal",
            currency=original.currency,
            actor_type=request.actor_type,
            tool_call_id=request.tool_call_id,
            idempotency_key=request.idempotency_key,
            lines=tuple(
                JournalPostingLine(
                    account_id=entry.account_id,
                    entry_type=(
                        JournalEntryType.CREDIT
                        if entry.entry_type is JournalEntryType.DEBIT
                        else JournalEntryType.DEBIT
                    ),
                    amount_cents=entry.amount_cents,
                )
                for entry in entries
            ),
        )
        validate_balance(posting.lines)
        return _PreparedPosting(
            posting,
            tuple(entry.line_number for entry in entries),
            reversal_of_transaction_id=original_id,
            reversal_reason=request.reason,
        )

    def get_audit_record(self, run_id: UUID, transaction_id: UUID) -> JournalAuditRecord:
        """Resolve the original and its optional sealed reversal from either transaction ID."""
        transaction = self._sealed_header(run_id, transaction_id)
        if transaction.reversal_of_transaction_id is None:
            original = transaction
            reversal = self._journals.get_reversal(run_id, transaction_id)
        else:
            original = self._sealed_header(run_id, transaction.reversal_of_transaction_id)
            reversal = transaction
        return JournalAuditRecord(
            original=self._with_entries(original),
            reversal=None if reversal is None else self._with_entries(reversal),
        )

    def _sealed_header(self, run_id: UUID, transaction_id: UUID) -> JournalTransactionRead:
        transaction = self._journals.get_transaction_snapshot(run_id, transaction_id)
        if transaction is None or not transaction.sealed:
            raise JournalTransactionNotFoundError(run_id, transaction_id)
        return transaction

    def _with_entries(self, transaction: JournalTransactionRead) -> JournalPostingResult:
        return JournalPostingResult(
            transaction=transaction,
            entries=self._journals.list_entry_snapshots(transaction.run_id, transaction.id),
        )
