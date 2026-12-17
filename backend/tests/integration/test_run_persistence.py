"""PostgreSQL constraints, run isolation, and concurrent transitions."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from queue import Queue
from time import monotonic, sleep
from uuid import uuid4

import pytest
from sqlalchemy import delete, text
from sqlalchemy.exc import IntegrityError

from ledgerbench.db.session import create_session_factory
from ledgerbench.runs.enums import ExecutionMode, RunStatus
from ledgerbench.runs.exceptions import BenchmarkRunNotFoundError, InvalidRunTransitionError
from ledgerbench.runs.models import BenchmarkRun
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.runs.schemas import BenchmarkRunCreate, BenchmarkRunRead
from ledgerbench.runs.service import BenchmarkRunService

pytestmark = pytest.mark.integration

RUN_CONFIGURATION = BenchmarkRunCreate(
    scenario_key="double-refund",
    scenario_version="1",
    model_provider="example",
    model_name="test-model",
    execution_mode=ExecutionMode.PROTECTED,
)
NOW = datetime(2026, 1, 3, tzinfo=UTC)
EARLIER = NOW - timedelta(seconds=1)
LATER = NOW + timedelta(seconds=1)


def service_for(session):
    return BenchmarkRunService(BenchmarkRunRepository(session))


@pytest.fixture
def committed_runs(migrated_engine):
    factory = create_session_factory(migrated_engine)
    with factory.begin() as session:
        service = service_for(session)
        ids = (service.create(RUN_CONFIGURATION).id, service.create(RUN_CONFIGURATION).id)
    try:
        yield factory, ids
    finally:
        with factory.begin() as session:
            session.execute(delete(BenchmarkRun).where(BenchmarkRun.id.in_(ids)))


def test_identical_configurations_get_independent_runs(committed_runs):
    factory, (first_id, second_id) = committed_runs
    assert first_id != second_id

    with factory.begin() as session:
        first = service_for(session).transition(first_id, RunStatus.INITIALIZING)
        assert first.started_at >= first.created_at
        assert first.started_at.utcoffset() == timedelta(0)
        assert first.completed_at is None

    with factory() as session:
        service = service_for(session)
        first = BenchmarkRunRead.model_validate(service.get(first_id))
        second = BenchmarkRunRead.model_validate(service.get(second_id))
        assert first.scenario_key == second.scenario_key
        assert first.model_name == second.model_name
        assert first.status is RunStatus.INITIALIZING
        assert second.status is RunStatus.QUEUED
        assert second.started_at is second.completed_at is None


def test_explicit_rollback_reverts_inserts_and_transitions(committed_runs):
    factory, (run_id, _) = committed_runs
    with factory() as session:
        service = service_for(session)
        uncommitted_id = service.create(RUN_CONFIGURATION).id
        service.transition(run_id, RunStatus.CANCELLED)
        session.rollback()

    with factory() as session:
        service = service_for(session)
        with pytest.raises(BenchmarkRunNotFoundError):
            service.get(uncommitted_id)
        run = service.get(run_id)
        assert run.status is RunStatus.QUEUED
        assert run.started_at is run.completed_at is None


_RAW_INSERT = text(
    "INSERT INTO benchmark_runs "
    "(id, scenario_key, scenario_version, model_provider, model_name, execution_mode, status, "
    "created_at, started_at, completed_at, failure_reason) VALUES "
    "(:id, :scenario_key, :scenario_version, :model_provider, :model_name, :execution_mode, "
    ":status, :created_at, :started_at, :completed_at, :failure_reason)"
)


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        ({"execution_mode": "invalid"}, "execution_mode"),
        ({"status": "invalid", "started_at": NOW}, "status"),
        ({"scenario_key": "\u00a0\t"}, "scenario_key_nonblank"),
        ({"scenario_version": ""}, "scenario_version_nonblank"),
        ({"model_provider": "  "}, "model_provider_nonblank"),
        ({"model_name": "\n"}, "model_name_nonblank"),
        ({"started_at": NOW}, "started_at_by_status"),
        ({"status": "running"}, "started_at_by_status"),
        ({"status": "completed", "started_at": NOW}, "completed_at_by_status"),
        ({"status": "initializing", "started_at": EARLIER}, "timestamp_order"),
        ({"status": "cancelled", "completed_at": EARLIER}, "timestamp_order"),
        ({"status": "completed", "started_at": LATER, "completed_at": NOW}, "timestamp_order"),
        ({"status": "failed", "started_at": NOW, "completed_at": LATER}, "failure_reason"),
        (
            {
                "status": "timed_out",
                "started_at": NOW,
                "completed_at": LATER,
                "failure_reason": "raw exception details",
            },
            "failure_reason",
        ),
        ({"failure_reason": "unexpected text"}, "failure_reason"),
    ],
)
def test_database_constraints_reject_invalid_rows(migrated_engine, values, constraint):
    parameters = (
        RUN_CONFIGURATION.model_dump(mode="json")
        | {
            "id": uuid4(),
            "status": "queued",
            "created_at": NOW,
            "started_at": None,
            "completed_at": None,
            "failure_reason": None,
        }
        | values
    )
    with pytest.raises(IntegrityError) as error, migrated_engine.begin() as connection:
        connection.execute(_RAW_INSERT, parameters)
    assert error.value.orig.diag.constraint_name == f"ck_benchmark_runs_{constraint}"


def test_database_rejects_null_config(migrated_engine):
    with pytest.raises(IntegrityError) as error, migrated_engine.begin() as connection:
        connection.execute(
            _RAW_INSERT,
            RUN_CONFIGURATION.model_dump(mode="json")
            | {
                "id": uuid4(),
                "scenario_key": None,
                "status": "queued",
                "created_at": NOW,
                "started_at": None,
                "completed_at": None,
                "failure_reason": None,
            },
        )
    assert error.value.orig.diag.column_name == "scenario_key"


def test_conflicting_transition_waits_then_validates_fresh_state(committed_runs, migrated_engine):
    factory, (run_id, _) = committed_runs
    waiting_pid = Queue(maxsize=1)

    def competing_transition():
        with factory.begin() as session:
            session.execute(text("SET LOCAL statement_timeout = '10s'"))
            service = service_for(session)
            stale = service.get(run_id)
            assert stale.status is RunStatus.QUEUED
            waiting_pid.put(session.scalar(text("SELECT pg_backend_pid()")), timeout=5)
            service.transition(run_id, RunStatus.INITIALIZING)

    with ThreadPoolExecutor(max_workers=1) as executor:
        with factory.begin() as session:
            owner = session.scalar(text("SELECT pg_backend_pid()"))
            winner = service_for(session).transition(run_id, RunStatus.INITIALIZING)
            waiting = executor.submit(competing_transition)
            waiter = waiting_pid.get(timeout=5)
            with migrated_engine.connect() as observer:
                deadline = monotonic() + 5
                check = text("SELECT :owner = ANY(pg_blocking_pids(:waiter))")
                while not observer.scalar(check, {"owner": owner, "waiter": waiter}):
                    if monotonic() >= deadline:
                        pytest.fail("The competing transition did not wait on the row lock")
                    sleep(0.02)
        with pytest.raises(InvalidRunTransitionError) as rejected:
            waiting.result(timeout=8)
        assert rejected.value.current_status is RunStatus.INITIALIZING

    with factory() as session:
        persisted = service_for(session).get(run_id)
        assert persisted.status is RunStatus.INITIALIZING
        assert persisted.started_at == winner.started_at


def test_different_runs_transition_while_first_run_remains_locked(committed_runs):
    factory, (first_id, second_id) = committed_runs

    def transition_other_run():
        with factory.begin() as session:
            return service_for(session).transition(second_id, RunStatus.CANCELLED).status

    with ThreadPoolExecutor(max_workers=1) as executor:
        with factory.begin() as session:
            service_for(session).transition(first_id, RunStatus.INITIALIZING)
            other = executor.submit(transition_other_run)
            assert other.result(timeout=5) is RunStatus.CANCELLED

    with factory() as session:
        service = service_for(session)
        assert service.get(first_id).status is RunStatus.INITIALIZING
        cancelled = service.get(second_id)
        assert cancelled.started_at is None
        assert cancelled.completed_at >= cancelled.created_at
