"""Persistence for benchmark runs within the caller's session."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from ledgerbench.runs.models import BenchmarkRun


class BenchmarkRunRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, run: BenchmarkRun) -> None:
        self._session.add(run)
        self.flush()

    def get(self, run_id: UUID) -> BenchmarkRun | None:
        return self._session.get(BenchmarkRun, run_id)

    def get_for_update(self, run_id: UUID) -> BenchmarkRun | None:
        """Lock the row and replace cached ORM state with the locked values."""
        statement = (
            select(BenchmarkRun)
            .where(BenchmarkRun.id == run_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return self._session.scalars(statement).one_or_none()

    def flush(self) -> None:
        self._session.flush()
