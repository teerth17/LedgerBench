"""Ledger account persistence within the caller's session."""

from collections.abc import Collection, Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from ledgerbench.ledger.accounts.models import LedgerAccount


class LedgerAccountRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, account: LedgerAccount) -> None:
        """Stage an account for the caller's next flush."""
        self._session.add(account)

    def get(self, run_id: UUID, account_id: UUID) -> LedgerAccount | None:
        query = select(LedgerAccount).where(
            LedgerAccount.run_id == run_id,
            LedgerAccount.id == account_id,
        )
        return self._session.scalars(query).one_or_none()

    def get_by_code(self, run_id: UUID, code: str) -> LedgerAccount | None:
        query = select(LedgerAccount).where(
            LedgerAccount.run_id == run_id,
            LedgerAccount.code == code,
        )
        return self._session.scalars(query).one_or_none()

    def list_for_run(self, run_id: UUID) -> Sequence[LedgerAccount]:
        query = (
            select(LedgerAccount).where(LedgerAccount.run_id == run_id).order_by(LedgerAccount.code)
        )
        return self._session.scalars(query).all()

    def get_by_codes(self, run_id: UUID, codes: Sequence[str]) -> Sequence[LedgerAccount]:
        query = select(LedgerAccount).where(
            LedgerAccount.run_id == run_id,
            LedgerAccount.code.in_(codes),
        )
        return self._session.scalars(query).all()

    def get_by_ids(self, run_id: UUID, account_ids: Collection[UUID]) -> Sequence[LedgerAccount]:
        query = select(LedgerAccount).where(
            LedgerAccount.run_id == run_id,
            LedgerAccount.id.in_(account_ids),
        )
        return self._session.scalars(query).all()

    def flush(self) -> None:
        self._session.flush()
