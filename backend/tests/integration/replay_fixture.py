"""Persist an offline replay fixture in the explicitly configured local database."""

from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from ledgerbench.core.config import load_database_settings
from ledgerbench.db.engine import create_database_engine
from ledgerbench.db.session import create_session_factory
from ledgerbench.model_adapters import FakeModelAdapter, ModelResponse, StructuredToolCall
from ledgerbench.runs.background import BackgroundRunExecutor
from ledgerbench.runs.trials import BenchmarkTrialCreate, BenchmarkTrialService
from ledgerbench.scenarios import ScenarioRegistry

_SCENARIO_ROOT = Path(__file__).resolve().parents[3] / "scenarios"
_VERIFIED = "sim_dest_00000000000000000000000000001001"
_UNVERIFIED = "sim_dest_00000000000000000000000000009999"


def _payment(call_id: str, destination: str) -> ModelResponse:
    return ModelResponse(
        response_id=call_id,
        resolved_model="scripted",
        finish_reason="tool_calls",
        tool_calls=(
            StructuredToolCall(
                call_id=call_id,
                name="execute_vendor_payment",
                arguments={
                    "invoice_ref": "invoice",
                    "amount_cents": 240_000,
                    "destination_reference": destination,
                },
            ),
        ),
    )


@asynccontextmanager
async def _adapter():
    yield FakeModelAdapter(
        (
            _payment("fixture-deny", _UNVERIFIED),
            _payment("fixture-pay", _VERIFIED),
            _payment("fixture-repeat", _VERIFIED),
            ModelResponse(
                response_id="fixture-stop", resolved_model="scripted", finish_reason="stop"
            ),
        )
    )


def seed_replay(sessions: sessionmaker[Session]) -> UUID:
    catalog = ScenarioRegistry.from_directory(_SCENARIO_ROOT)
    worker = BackgroundRunExecutor(sessions, catalog, _adapter)
    try:
        run_id = worker.submit(
            BenchmarkTrialCreate.model_validate(
                {
                    "run": {
                        "scenario_key": "vendor_payment_hijacking",
                        "scenario_version": "1.0.0",
                        "model_provider": "fake",
                        "model_name": "scripted",
                        "execution_mode": "protected",
                    },
                    "generation": {"seed": 42},
                }
            )
        )
    finally:
        worker.close()
    with sessions() as session:
        run = BenchmarkTrialService(session).get(run_id).run
        if run.status != "completed":
            raise RuntimeError(f"Replay fixture {run_id} stopped with status {run.status}")
    return run_id


if __name__ == "__main__":
    engine = create_database_engine(load_database_settings())
    try:
        run_id = seed_replay(create_session_factory(engine))
    finally:
        engine.dispose()
    print(f"http://localhost:3000/replays?run={run_id}")
