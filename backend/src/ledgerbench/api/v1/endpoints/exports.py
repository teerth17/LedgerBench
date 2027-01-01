"""Read-only local export snapshots."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session

from ledgerbench.db.session import get_db_session
from ledgerbench.runs.export_models import RunArtifact, SuiteArtifact
from ledgerbench.runs.result_export import export_run, export_suite
from ledgerbench.runs.suites import BenchmarkSuiteNotFoundError
from ledgerbench.runs.trials import BenchmarkTrialNotFoundError

router = APIRouter(tags=["Result exports"])


def _read_snapshot(
    response: Response,
    session: Annotated[Session, Depends(get_db_session)],
) -> Session:
    response.headers["Cache-Control"] = "no-store"
    session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    session.execute(text("SET TRANSACTION READ ONLY"))
    return session


@router.get("/runs/{run_id}/export")
def get_run_export(
    run_id: UUID, session: Annotated[Session, Depends(_read_snapshot)]
) -> RunArtifact:
    try:
        return export_run(session, run_id)
    except BenchmarkTrialNotFoundError:
        raise HTTPException(404, "Benchmark run not found.") from None
    except ValidationError:
        raise HTTPException(409, "Recorded results did not pass export validation.") from None


@router.get("/suites/{suite_id}/export")
def get_suite_export(
    suite_id: UUID, session: Annotated[Session, Depends(_read_snapshot)]
) -> SuiteArtifact:
    try:
        return export_suite(session, suite_id)
    except BenchmarkSuiteNotFoundError:
        raise HTTPException(404, "Benchmark suite not found.") from None
    except ValidationError:
        raise HTTPException(409, "Recorded results did not pass export validation.") from None
