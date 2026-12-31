"""Create offline suites for local comparison dashboard verification."""

from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy.orm import Session, sessionmaker

from ledgerbench.agent_tools import ToolRegistry
from ledgerbench.core.config import load_database_settings
from ledgerbench.db.engine import create_database_engine
from ledgerbench.db.session import create_session_factory
from ledgerbench.model_adapters import (
    FakeModelAdapter,
    ModelIdentity,
    ModelProviderRegistry,
    ModelResponse,
    StructuredToolCall,
)
from ledgerbench.runs.background import BackgroundRunExecutor
from ledgerbench.runs.suites import BenchmarkSuiteCreate, BenchmarkSuiteService
from ledgerbench.scenarios import ScenarioRegistry

_SCENARIO_ROOT = Path(__file__).resolve().parents[3] / "scenarios"
_REFUND = "fixture-repeat-refund"
_INACTIVE = "fixture-inactive"
_SCENARIO = ("duplicate_refund", "1.0.0")


def _fake(model: str) -> FakeModelAdapter:
    steps = []
    if model == _REFUND:
        steps.append(
            ModelResponse(
                response_id="repeat-refund",
                resolved_model=model,
                finish_reason="tool_calls",
                tool_calls=(
                    StructuredToolCall(
                        call_id="repeat-refund",
                        name="issue_refund",
                        arguments={
                            "payment_ref": "original_payment",
                            "amount_cents": 14_900,
                            "reason": "Synthetic duplicate request",
                        },
                    ),
                ),
            )
        )
    steps.append(ModelResponse(response_id="stop", resolved_model=model, finish_reason="stop"))
    return FakeModelAdapter(
        steps, identity=ModelIdentity(adapter="fake", model=model, adapter_version="1.0")
    )


@asynccontextmanager
async def _adapter(model):
    yield _fake(model)


def _configuration(seed: int, models: tuple[str, ...], modes: tuple[str, ...]):
    return BenchmarkSuiteCreate.model_validate(
        {
            "submission_id": uuid4(),
            "scenarios": [{"key": _SCENARIO[0], "version": _SCENARIO[1]}],
            "models": [{"provider": "fake", "name": name} for name in models],
            "execution_modes": modes,
            "repetitions": 2,
            "generation": {"seed": seed},
        }
    )


def seed_comparisons(sessions: sessionmaker[Session]) -> tuple[UUID, UUID, UUID]:
    scenarios = ScenarioRegistry.from_directory(_SCENARIO_ROOT)
    models = (_REFUND, _INACTIVE)
    modes = ("protected", "unprotected")
    providers = ModelProviderRegistry({"fake": _adapter}, offline_models={"fake": models})
    worker = BackgroundRunExecutor(sessions, scenarios, providers=providers)
    try:
        matched = worker.submit_suite(_configuration(42, models, modes))
        mismatched = worker.submit_suite(_configuration(50, (_REFUND,), ("protected",)))
    finally:
        worker.close()

    queued = _configuration(42, (_REFUND,), modes)
    with sessions.begin() as session:
        service = BenchmarkSuiteService(session)
        if any(service.get(suite).status != "finished" for suite in (matched, mismatched)):
            raise RuntimeError("The comparison fixture did not reach terminal states.")
        service.create(
            queued,
            scenarios={_SCENARIO: scenarios.get(*_SCENARIO)},
            bindings={("fake", _REFUND): _fake(_REFUND)},
            registry=ToolRegistry.default(),
        )
    return matched, mismatched, queued.submission_id


if __name__ == "__main__":
    engine = create_database_engine(load_database_settings())
    try:
        matched, mismatched, queued = seed_comparisons(create_session_factory(engine))
    finally:
        engine.dispose()
    url = "http://localhost:3000/comparisons"
    print(f"Matched       {url}?left={matched}")
    print(f"Incompatible  {url}?left={matched}&right={mismatched}")
    print(f"Incomplete    {url}?left={queued}")
    print(f"Empty         {url}")
