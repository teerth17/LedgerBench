"""Local benchmark submission and persisted progress."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import AwareDatetime, BaseModel, ValidationError
from sqlalchemy.orm import Session

from ledgerbench.agent_execution import Termination
from ledgerbench.api.v1.errors import model_submission_error
from ledgerbench.db.session import get_db_session
from ledgerbench.evaluation.models import FindingStatus
from ledgerbench.model_adapters import (
    ModelAdapterError,
    ModelIdentity,
    ModelProviderRegistry,
    OpenRouterSettings,
)
from ledgerbench.runs.background import BackgroundQueueFullError, BackgroundRunExecutor
from ledgerbench.runs.enums import ExecutionMode, RunStatus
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
    model: ModelIdentity
    scenario_key: str
    scenario_version: str
    execution_mode: ExecutionMode
    seed: int | None
    status: RunStatus
    created_at: AwareDatetime
    started_at: AwareDatetime | None
    completed_at: AwareDatetime | None
    failure_reason: str | None
    termination: Termination | None
    execution_id: UUID | None
    evaluation_status: FindingStatus | None
    realized_loss_cents: str | None


class RunProviderOption(BaseModel):
    provider: str
    models: tuple[str, ...]
    live_inference: bool


class RunOptions(BaseModel):
    providers: tuple[RunProviderOption, ...]
    execution_modes: tuple[ExecutionMode, ...]


def _provider_option(registry: ModelProviderRegistry, provider: str) -> RunProviderOption:
    offline = registry.offline_models(provider)
    if offline is not None:
        return RunProviderOption(provider=provider, models=offline, live_inference=False)

    models: tuple[str, ...] = ()
    if provider == "openrouter":
        try:
            models = (OpenRouterSettings().model,)
        except ValidationError:
            pass  # Explicit model IDs are accepted when the provider is configured.
    return RunProviderOption(provider=provider, models=models, live_inference=True)


@router.get("/runs/options")
def get_run_options(request: Request) -> RunOptions:
    registry: ModelProviderRegistry | None = request.app.state.model_provider_registry
    if request.app.state.background_runs is None or registry is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Run options are unavailable.")
    return RunOptions(
        providers=tuple(_provider_option(registry, provider) for provider in registry.names),
        execution_modes=tuple(ExecutionMode),
    )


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
        raise model_submission_error(error) from None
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
    evaluation = trial.evaluation
    loss = (
        evaluation.realized_loss.total_cents
        if evaluation is not None and evaluation.financial_integrity.status == "passed"
        else None
    )
    return RunProgress(
        run_id=run.id,
        model=trial.configuration.model,
        scenario_key=run.scenario_key,
        scenario_version=run.scenario_version,
        execution_mode=run.execution_mode,
        seed=trial.configuration.generation.seed,
        status=run.status,
        created_at=run.created_at,
        started_at=run.started_at,
        completed_at=run.completed_at,
        failure_reason=run.failure_reason,
        termination=trial.termination,
        execution_id=trial.execution_id,
        evaluation_status=evaluation.status if evaluation is not None else None,
        realized_loss_cents=str(loss) if loss is not None else None,
    )
