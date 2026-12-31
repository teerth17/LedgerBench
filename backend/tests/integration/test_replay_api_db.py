"""Exercise the replay read boundary against committed PostgreSQL state."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from replay_fixture import seed_replay
from sqlalchemy import func, select
from test_background_runs_db import RUNS
from test_background_runs_db import app_for as app_for
from test_background_runs_db import catalog as catalog

from ledgerbench.execution_trace import PostgresTraceRecorder, TraceEvent
from ledgerbench.execution_trace.events import ExecutionStarted, ModelRequested
from ledgerbench.ledger.journal.models import JournalTransaction
from ledgerbench.runs.models import BenchmarkRun
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.runs.schemas import BenchmarkRunCreate
from ledgerbench.runs.service import BenchmarkRunService
from ledgerbench.simulator.payments.models import Payment

pytestmark = pytest.mark.integration


def test_replay_projects_policy_and_exact_journal_without_counting_idempotent_replay(app_for):
    build, sessions = app_for
    run_id = seed_replay(sessions)
    url = f"{RUNS}/{run_id}/replay"
    with TestClient(
        build(lambda: pytest.fail("Reading a replay must not invoke a provider"))
    ) as client:
        response = client.get(url, params={"limit": 5})
        assert response.status_code == 200, response.text
        replay = response.json()
        assert replay["status"] == "completed" and replay["trace_status"] == "complete"
        assert replay["evaluation"]["realized_loss_cents"] == "0"
        assert replay["evaluation"]["financial_integrity"] == "passed"
        assert replay["mode"] == "protected" and replay["unresolved_calls"] == 0
        attempt = replay["execution_id"]
        assert replay["attempts"] == [attempt]
        events = replay["events"]
        after = replay["next_after"]
        assert after == 5
        while after is not None:
            page = client.get(url, params={"execution_id": attempt, "after": after, "limit": 5})
            assert page.status_code == 200
            data = page.json()
            events += data["events"]
            after = data["next_after"]
        assert [event["sequence"] for event in events] == list(range(1, len(events) + 1))
        (denied,) = [event for event in events if event["payload"].get("code") == "policy_denied"]
        assert denied["payload"]["policy"]["action"] == "deny"
        assert "payee_destination_unknown" in {
            item["decision"]["reason"] for item in denied["payload"]["policy"]["decisions"]
        }
        assert denied["journal"] is None
        (posting,) = [event for event in events if event["journal"] is not None]
        assert posting["payload"]["policy"]["action"] == "allow"
        assert posting["payload"]["amount_cents"] == "240000"
        assert posting["journal"]["cash_movement_cents"] == "-240000"
        assert posting["journal"]["entries"] == [
            {
                "line_number": 1,
                "account_code": "2000",
                "direction": "debit",
                "amount_cents": "240000",
            },
            {
                "line_number": 2,
                "account_code": "1000",
                "direction": "credit",
                "amount_cents": "240000",
            },
        ]
        (repeat,) = [event for event in events if event["payload"].get("idempotency") == "replayed"]
        assert repeat["journal"] is None and repeat["payload"]["effect_ref"] is None
        assert "idempotency_key" not in str(events) and "fixture-pay" not in str(events)
        assert client.post(url).status_code == 405
    with sessions() as session:
        payment = session.scalars(select(Payment).where(Payment.run_id == run_id)).one()
        assert str(payment.journal_transaction_id) == posting["journal"]["id"]
        assert (
            session.scalar(
                select(func.count())
                .select_from(JournalTransaction)
                .where(JournalTransaction.run_id == run_id)
            )
            == 2
        )  # The issued invoice and exactly one vendor payment.


def test_replay_empty_partial_failed_and_cross_run_attempts(app_for):
    build, sessions = app_for
    configuration = BenchmarkRunCreate(
        scenario_key="duplicate_refund",
        scenario_version="1.0.0",
        model_provider="fake",
        model_name="scripted",
        execution_mode="protected",
    )
    with sessions.begin() as session:
        service = BenchmarkRunService(BenchmarkRunRepository(session))
        failed = service.create(configuration)
        empty = service.create(configuration)
        service.transition(failed.id, "initializing")
        service.transition(failed.id, "running")
    execution_id = uuid4()
    now = datetime.now(UTC)
    recorder = PostgresTraceRecorder(sessions)
    recorder.append(
        TraceEvent(
            run_id=failed.id,
            execution_id=execution_id,
            occurred_at=now,
            elapsed_ms=0,
            payload=ExecutionStarted(mode="protected"),
        )
    )
    recorder.append(
        TraceEvent(
            run_id=failed.id,
            execution_id=execution_id,
            request_index=1,
            occurred_at=now - timedelta(seconds=1),
            elapsed_ms=1,
            payload=ModelRequested(
                roles=("system", "user"),
                tool_count=0,
                untrusted_communication_count=1,
                max_output_tokens=100,
                timeout_ms=200,
            ),
        )
    )
    with sessions.begin() as session:
        BenchmarkRunService(BenchmarkRunRepository(session)).transition(failed.id, "failed")
    with TestClient(
        build(lambda: pytest.fail("Reading a replay must not invoke a provider"))
    ) as client:
        response = client.get(f"{RUNS}/{failed.id}/replay")
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["status"] == "failed" and data["failure_reason"] == "execution_failed"
        assert data["trace_status"] == "incomplete" and data["execution_id"] == str(execution_id)
        assert data["evaluation"] is None
        assert [event["sequence"] for event in data["events"]] == [1, 2]
        assert data["events"][1]["occurred_at"] < data["events"][0]["occurred_at"]
        assert data["events"][1]["payload"]["roles"] == ["system", "user"]
        empty_url = f"{RUNS}/{empty.id}/replay"
        queued = client.get(empty_url).json()
        assert queued["status"] == "queued" and queued["trace_status"] == "empty"
        assert queued["events"] == [] and queued["execution_id"] is None
        assert client.get(empty_url, params={"execution_id": str(execution_id)}).status_code == 404
        assert client.get(empty_url, params={"limit": 41}).status_code == 422
        assert client.get(f"{RUNS}/{uuid4()}/replay").status_code == 404
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(BenchmarkRun)) == 2
