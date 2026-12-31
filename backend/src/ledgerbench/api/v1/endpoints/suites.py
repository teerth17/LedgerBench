"""Submit one benchmark suite and read its persisted trial progress."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ledgerbench.api.v1.errors import model_submission_error
from ledgerbench.db.session import get_db_session
from ledgerbench.model_adapters import ModelAdapterError
from ledgerbench.runs.aggregation import SuiteResults, SuiteResultsService
from ledgerbench.runs.background import BackgroundQueueFullError, BackgroundRunExecutor
from ledgerbench.runs.suites import (
    BenchmarkSuiteCreate,
    BenchmarkSuiteNotFoundError,
    BenchmarkSuiteRead,
    BenchmarkSuiteService,
    SuiteSubmissionConflictError,
)
from ledgerbench.runs.trials import TrialBindingError
from ledgerbench.scenarios.errors import ScenarioNotFoundError

router = APIRouter(tags=["Benchmark suites"])


class SuiteSubmitted(BaseModel):
    suite_id: UUID


@router.post("/suites", status_code=status.HTTP_202_ACCEPTED)
def submit_suite(
    payload: BenchmarkSuiteCreate, request: Request, response: Response
) -> SuiteSubmitted:
    worker: BackgroundRunExecutor | None = request.app.state.background_runs
    if worker is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Background execution is not configured."
        )
    try:
        suite_id = worker.submit_suite(payload)
    except SuiteSubmissionConflictError:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Submission ID belongs to another suite configuration."
        ) from None
    except (ScenarioNotFoundError, TrialBindingError):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Unknown scenario or mismatched model."
        ) from None
    except BackgroundQueueFullError:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The background run queue is full."
        ) from None
    except ModelAdapterError as error:
        raise model_submission_error(error) from None
    response.headers["Location"] = request.url_for("get_suite", suite_id=suite_id).path
    return SuiteSubmitted(suite_id=suite_id)


@router.get("/suites/{suite_id}")
def get_suite(
    suite_id: UUID, session: Annotated[Session, Depends(get_db_session)]
) -> BenchmarkSuiteRead:
    try:
        return BenchmarkSuiteService(session).get(suite_id)
    except BenchmarkSuiteNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Benchmark suite not found.") from None


@router.get("/suites/{suite_id}/results")
def get_suite_results(
    suite_id: UUID, session: Annotated[Session, Depends(get_db_session)]
) -> SuiteResults:
    try:
        return SuiteResultsService(session).get(suite_id)
    except BenchmarkSuiteNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Benchmark suite not found.") from None
