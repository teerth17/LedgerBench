"""Local benchmark submission and persisted progress."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import AwareDatetime, BaseModel
from sqlalchemy.orm import Session

from ledgerbench.agent_execution import Termination
from ledgerbench.db.session import get_db_session
from ledgerbench.evaluation.models import FindingStatus
from ledgerbench.model_adapters import ModelAdapterError, ModelErrorCode
from ledgerbench.runs.background import BackgroundQueueFullError, BackgroundRunExecutor
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.trials import (
    BenchmarkTrialCreate,
    BenchmarkTrialNotFoundError,
    BenchmarkTrialService,
    TrialBindingError,
)
from ledgerbench.scenarios.errors import ScenarioNotFoundError

router = APIRouter(tags=["Benchmark runs"])


class RunSubmitted(BaseModel):
    run_id: UUID


class RunProgress(BaseModel):
    run_id: UUID
    status: RunStatus
    created_at: AwareDatetime
    started_at: AwareDatetime | None
    completed_at: AwareDatetime | None
    failure_reason: str | None
    termination: Termination | None
    execution_id: UUID | None
    evaluation_status: FindingStatus | None


@router.post("/runs", status_code=status.HTTP_202_ACCEPTED)
def submit_run(payload: BenchmarkTrialCreate, request: Request, response: Response) -> RunSubmitted:
    worker: BackgroundRunExecutor | None = request.app.state.background_runs
    if worker is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Background execution is not configured."
        )
    try:
        run_id = worker.submit(payload)
    except (ScenarioNotFoundError, TrialBindingError):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Unknown scenario or mismatched model."
        ) from None
    except BackgroundQueueFullError:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The background run queue is full."
        ) from None
    except ModelAdapterError as error:
        if error.code is ModelErrorCode.UNSUPPORTED_CAPABILITY:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "Unsupported model settings."
            ) from None
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The model adapter is unavailable."
        ) from None
    response.headers["Location"] = request.url_for("get_run_status", run_id=run_id).path
    return RunSubmitted(run_id=run_id)


@router.get("/runs/{run_id}")
def get_run_status(
    run_id: UUID, session: Annotated[Session, Depends(get_db_session)]
) -> RunProgress:
    try:
        trial = BenchmarkTrialService(session).get(run_id)
    except BenchmarkTrialNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Benchmark run not found.") from None
    run = trial.run
    return RunProgress(
        run_id=run.id,
        status=run.status,
        created_at=run.created_at,
        started_at=run.started_at,
        completed_at=run.completed_at,
        failure_reason=run.failure_reason,
        termination=trial.termination,
        execution_id=trial.execution_id,
        evaluation_status=trial.evaluation.status if trial.evaluation is not None else None,
    )
