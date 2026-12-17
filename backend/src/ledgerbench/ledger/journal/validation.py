"""Exact validation of a complete posting's debit and credit sides."""

from collections.abc import Sequence

from ledgerbench.ledger.enums import JournalEntryType
from ledgerbench.ledger.exceptions import UnbalancedJournalTransactionError
from ledgerbench.ledger.journal.schemas import JournalPostingLine


def validate_balance(lines: Sequence[JournalPostingLine]) -> None:
    debits = sum(line.amount_cents for line in lines if line.entry_type is JournalEntryType.DEBIT)
    credits = sum(line.amount_cents for line in lines if line.entry_type is JournalEntryType.CREDIT)
    if not debits or not credits or debits != credits:
        raise UnbalancedJournalTransactionError(
            "A journal posting requires equal positive debit and credit totals"
        )
