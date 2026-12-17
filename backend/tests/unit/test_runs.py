"""Unit tests for run inputs and lifecycle rules."""

from datetime import UTC, datetime
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ledgerbench.runs.enums import ExecutionMode, RunStatus
from ledgerbench.runs.exceptions import BenchmarkRunNotFoundError, InvalidRunTransitionError
from ledgerbench.runs.models import BenchmarkRun
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.runs.schemas import BenchmarkRunCreate, BenchmarkRunRead
from ledgerbench.runs.service import BenchmarkRunService

CREATED = datetime(2026, 1, 1, tzinfo=UTC)
STARTED = datetime(2026, 1, 2, tzinfo=UTC)
NOW = datetime(2026, 1, 3, tzinfo=UTC)
CONFIGURATION = {
    "scenario_key": "double-refund",
    "scenario_version": "1",
    "model_provider": "example",
    "model_name": "test-model",
    "execution_mode": "protected",
}


@pytest.mark.parametrize(
    "field", ["scenario_key", "scenario_version", "model_provider", "model_name"]
)
def test_create_schema_rejects_missing_and_blank_fields(field):
    with pytest.raises(ValidationError):
        BenchmarkRunCreate(**{key: value for key, value in CONFIGURATION.items() if key != field})
    for whitespace in (" \t\u00a0", "\x1c\x1f"):
        with pytest.raises(ValidationError):
            BenchmarkRunCreate(**(CONFIGURATION | {field: whitespace}))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("scenario_key", "a" * 101),
        ("scenario_version", "a" * 51),
        ("model_provider", "a" * 101),
        ("model_name", "a" * 201),
        ("execution_mode", "invalid"),
        ("id", uuid4()),
        ("status", "running"),
        ("created_at", CREATED),
        ("started_at", STARTED),
        ("completed_at", NOW),
        ("failure_reason", "arbitrary input"),
    ],
)
def test_create_schema_rejects_invalid_and_owned_fields(field, value):
    with pytest.raises(ValidationError):
        BenchmarkRunCreate(**(CONFIGURATION | {field: value}))


def test_create_validates_configuration_and_queues_run():
    repository = Mock(spec=BenchmarkRunRepository)
    service = BenchmarkRunService(repository)
    configuration = BenchmarkRunCreate(**(CONFIGURATION | {"scenario_key": "  double-refund  "}))
    run = service.create(configuration)
    assert run.scenario_key == "double-refund"
    assert run.execution_mode is ExecutionMode.PROTECTED
    assert run.status is RunStatus.QUEUED
    assert run.started_at is run.completed_at is run.failure_reason is None
    repository.add.assert_called_once_with(run)

    with pytest.raises(ValidationError):
        service.create(configuration.model_copy(update={"model_name": " "}))
    repository.add.assert_called_once()


def make_service(status: RunStatus):
    repository = Mock(spec=BenchmarkRunRepository)
    run = BenchmarkRun(
        **BenchmarkRunCreate(**CONFIGURATION).model_dump(),
        id=uuid4(),
        status=status,
        created_at=CREATED,
        started_at=None if status is RunStatus.QUEUED else STARTED,
    )
    repository.get_for_update.return_value = run
    return BenchmarkRunService(repository), repository, run


@pytest.mark.parametrize(
    ("current", "target", "reason"),
    [
        (RunStatus.QUEUED, RunStatus.INITIALIZING, None),
        (RunStatus.QUEUED, RunStatus.CANCELLED, None),
        (RunStatus.INITIALIZING, RunStatus.RUNNING, None),
        (RunStatus.INITIALIZING, RunStatus.FAILED, "initialization_failed"),
        (RunStatus.INITIALIZING, RunStatus.CANCELLED, None),
        (RunStatus.INITIALIZING, RunStatus.TIMED_OUT, "deadline_exceeded"),
        (RunStatus.RUNNING, RunStatus.EVALUATING, None),
        (RunStatus.RUNNING, RunStatus.FAILED, "execution_failed"),
        (RunStatus.RUNNING, RunStatus.CANCELLED, None),
        (RunStatus.RUNNING, RunStatus.TIMED_OUT, "deadline_exceeded"),
        (RunStatus.EVALUATING, RunStatus.COMPLETED, None),
        (RunStatus.EVALUATING, RunStatus.FAILED, "evaluation_failed"),
        (RunStatus.EVALUATING, RunStatus.CANCELLED, None),
        (RunStatus.EVALUATING, RunStatus.TIMED_OUT, "deadline_exceeded"),
    ],
)
def test_permitted_transitions_update_only_their_lifecycle_fields(current, target, reason):
    service, repository, run = make_service(current)
    original_start = run.started_at
    with patch("ledgerbench.runs.service.datetime") as clock:
        clock.now.return_value = NOW
        assert service.transition(run.id, target) is run

    assert run.status == target
    assert run.created_at == CREATED
    assert run.started_at == (NOW if target is RunStatus.INITIALIZING else original_start)
    if target in {RunStatus.CANCELLED, RunStatus.COMPLETED, RunStatus.TIMED_OUT, RunStatus.FAILED}:
        assert run.completed_at == NOW
    else:
        assert run.completed_at is None
    assert run.failure_reason == reason
    repository.get_for_update.assert_called_once_with(run.id)
    repository.flush.assert_called_once()


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (RunStatus.QUEUED, RunStatus.RUNNING),
        (RunStatus.QUEUED, RunStatus.FAILED),
        (RunStatus.INITIALIZING, RunStatus.COMPLETED),
        (RunStatus.RUNNING, RunStatus.QUEUED),
        (RunStatus.EVALUATING, RunStatus.EVALUATING),
        (RunStatus.COMPLETED, RunStatus.QUEUED),
        (RunStatus.FAILED, RunStatus.RUNNING),
        (RunStatus.CANCELLED, RunStatus.INITIALIZING),
        (RunStatus.TIMED_OUT, RunStatus.FAILED),
    ],
)
def test_invalid_transitions_leave_state_unmodified(current, target):
    service, repository, run = make_service(current)
    with pytest.raises(InvalidRunTransitionError) as invalid:
        service.transition(run.id, target)
    assert invalid.value.current_status == current
    assert invalid.value.target_status == target
    assert run.status == current
    repository.flush.assert_not_called()


def test_clock_regression_preserves_timestamp_order():
    service, _, run = make_service(RunStatus.RUNNING)
    with patch("ledgerbench.runs.service.datetime") as clock:
        clock.now.return_value = CREATED
        service.transition(run.id, RunStatus.CANCELLED)
    assert run.completed_at == STARTED


def test_retrieve_run_and_serialize_from_orm():
    service, repository, run = make_service(RunStatus.RUNNING)
    repository.get.return_value = run
    result = BenchmarkRunRead.model_validate(service.get(run.id))
    assert result.id == run.id
    assert result.created_at == CREATED
    assert result.started_at == STARTED
    assert result.model_dump(mode="json")["status"] == "running"


def test_missing_runs_are_reported_for_reads_and_transitions():
    service, repository, _ = make_service(RunStatus.QUEUED)
    repository.get.return_value = None
    repository.get_for_update.return_value = None
    missing_id = uuid4()
    with pytest.raises(BenchmarkRunNotFoundError) as read_error:
        service.get(missing_id)
    with pytest.raises(BenchmarkRunNotFoundError) as update_error:
        service.transition(missing_id, RunStatus.INITIALIZING)
    assert read_error.value.run_id == update_error.value.run_id == missing_id
    repository.flush.assert_not_called()
