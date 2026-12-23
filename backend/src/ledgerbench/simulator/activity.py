"""Shared write eligibility for communications and manual review."""

from uuid import UUID

from sqlalchemy.orm import Session

from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.exceptions import BenchmarkRunNotFoundError
from ledgerbench.runs.repository import BenchmarkRunRepository


class InvalidActivityRunStatusError(ValueError):
    """The benchmark run does not accept communication or review writes."""


def lock_active_run(session: Session, run_id: UUID) -> None:
    run = BenchmarkRunRepository(session).get_for_update(run_id)
    if run is None:
        raise BenchmarkRunNotFoundError(run_id)
    if run.status not in (RunStatus.INITIALIZING, RunStatus.RUNNING):
        raise InvalidActivityRunStatusError(
            f"Cannot record simulator activity in run state {run.status}"
        )
