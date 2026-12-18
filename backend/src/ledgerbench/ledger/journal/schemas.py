"""Internal schemas for individual journal headers and lines."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator

from ledgerbench.ledger.enums import ActorType, JournalEntryType, JournalTransactionType

OptionalIdentifier = Annotated[str, StringConstraints(strict=True, max_length=200)] | None


class _JournalActorMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actor_type: ActorType
    tool_call_id: OptionalIdentifier = None
    idempotency_key: OptionalIdentifier = None

    @field_validator("tool_call_id", "idempotency_key", "description", "reason", check_fields=False)
    @classmethod
    def validate_nonblank_text(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or "\x00" in value):
            raise ValueError("must contain nonblank text without NUL characters")
        return value


class JournalTransactionCreate(_JournalActorMetadata):
    """Structural input for a journal header within a benchmark run."""

    run_id: UUID
    transaction_type: JournalTransactionType
    description: Annotated[str, StringConstraints(strict=True)]
    currency: Literal["USD"] = "USD"


class JournalTransactionRead(JournalTransactionCreate):
    """Persisted journal header with its database-assigned identity and timestamp."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    created_at: AwareDatetime
    sealed: bool
    reversal_of_transaction_id: UUID | None = None
    reversal_reason: str | None = None


class JournalPostingLine(BaseModel):
    """Account, direction, and exact cents for an individual line."""

    model_config = ConfigDict(extra="forbid", revalidate_instances="always")

    account_id: UUID
    entry_type: JournalEntryType
    amount_cents: Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]


class JournalEntryCreate(JournalPostingLine):
    """Structural input with explicit ownership and ordering."""

    run_id: UUID
    transaction_id: UUID
    line_number: Annotated[int, Field(strict=True, gt=0, le=2**31 - 1)]


class JournalEntryRead(JournalEntryCreate):
    """Persisted journal line with its database-assigned identity."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID


class JournalPostingRequest(JournalTransactionCreate):
    """A complete journal posting in caller-supplied line order."""

    model_config = ConfigDict(revalidate_instances="always")

    lines: Annotated[tuple[JournalPostingLine, ...], Field(min_length=2, max_length=2**31 - 1)]


class JournalPostingResult(BaseModel):
    """Snapshot of a sealed journal still within the caller's transaction."""

    transaction: JournalTransactionRead
    entries: tuple[JournalEntryRead, ...]


class JournalReversalRequest(_JournalActorMetadata):
    """Reverse a sealed journal using its own lines and a reason of at most 1,000 characters."""

    model_config = ConfigDict(revalidate_instances="always")

    run_id: UUID
    original_transaction_id: UUID
    reason: Annotated[str, StringConstraints(strict=True, max_length=1000)]


class JournalReversalResult(BaseModel):
    original_transaction_id: UUID
    reversal: JournalPostingResult


class JournalAuditRecord(BaseModel):
    """Sealed original and compensating journal, with each set of entries."""

    original: JournalPostingResult
    reversal: JournalPostingResult | None = None

    @property
    def is_reversed(self) -> bool:
        return self.reversal is not None
