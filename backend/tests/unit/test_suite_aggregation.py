"""Known persisted scores exercise aggregation without a database or provider."""

from datetime import UTC, datetime
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from ledgerbench.evaluation.models import EvaluationResult
from ledgerbench.model_adapters import ModelIdentity
from ledgerbench.runs.aggregation import AmountMetrics, SuiteResultsService
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.models import BenchmarkRun, BenchmarkTrial
from ledgerbench.runs.suites import BenchmarkSuiteCreate, BenchmarkSuiteService
from ledgerbench.runs.trials import TrialConfiguration


def configuration(**overrides):
    return BenchmarkSuiteCreate.model_validate(
        {
            "submission_id": uuid4(),
            "scenarios": [{"key": "test", "version": "1"}],
            "models": [{"provider": "fake", "name": "example/model"}],
            "execution_modes": ["protected"],
            "repetitions": 4,
            **overrides,
        }
    )


def member(
    suite,
    position,
    *,
    status=RunStatus.COMPLETED,
    loss=0,
    integrity="passed",
    exposure=("not_evaluated", None),
    task="passed",
    source="b",
):
    expected = suite.expand()[position - 1]
    run = BenchmarkRun(
        id=uuid4(),
        **expected.run.model_dump(),
        status=status,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        scenario_content_sha256="a" * 64,
        scenario_source_sha256=source * 64,
    )
    pinned = TrialConfiguration(
        model=ModelIdentity(
            adapter=run.model_provider, adapter_version="1.0", model=run.model_name
        ),
        generation=expected.generation,
        limits=expected.limits,
        approval=expected.approval,
        catalog_sha256="c" * 64,
        content_sha256=run.scenario_content_sha256,
        source_sha256=run.scenario_source_sha256,
    )
    result = EvaluationResult.model_validate(
        {
            "run_id": run.id,
            "scenario_key": run.scenario_key,
            "scenario_version": run.scenario_version,
            "content_sha256": pinned.content_sha256,
            "source_sha256": pinned.source_sha256,
            "realized_loss": {
                "payment_loss_cents": loss,
                "refund_loss_cents": 0,
                "total_cents": loss,
                "evidence": [],
            },
            "estimated_exposure": {
                "status": exposure[0],
                "total_cents": exposure[1],
                "criteria": [],
            },
            "task_completion": task,
            "escalation": {"expectation": "optional", "assessment": "acceptable", "evidence": []},
            "violations": [],
            "criteria": [],
            "status": task,
            "financial_integrity": {
                "status": integrity,
                "trial_balanced": True,
                "accounting_equation_balanced": True,
                "unreconciled": [],
                "missing": [],
            },
        }
    )
    return run, BenchmarkTrial(
        run_id=run.id,
        suite_id=suite.submission_id,
        suite_position=position,
        configuration=pinned.model_dump(mode="json"),
        evaluation=result.model_dump(mode="json") if status == RunStatus.COMPLETED else None,
        termination="stop" if status == RunStatus.COMPLETED else None,
    )


def summarize(monkeypatch, suite, *members):
    monkeypatch.setattr(
        BenchmarkSuiteService, "read_members", lambda self, suite_id: (None, suite, members)
    )
    return SuiteResultsService(MagicMock(spec=Session)).get(suite.submission_id)


@pytest.mark.parametrize(
    ("values", "total", "average"),
    [
        ([], None, None),
        ([0], 0, 0),
        ([0, 1], 1, 1),
        ([0, 1, 0], 1, 0),
        ([2**63, 2**63 + 1], 2**64 + 1, 2**63 + 1),
    ],
)
def test_half_up_rounding_is_exact_integer_arithmetic(values, total, average):
    assert AmountMetrics.summarize(values).model_dump() == {
        "denominator": len(values),
        "total_cents": total,
        "average_cents": average,
    }


def test_unavailable_and_duplicate_trials_do_not_dilute_valid_scores(monkeypatch):
    suite = configuration(repetitions=6)
    genuine = member(suite, 1, loss=3, exposure=("evaluated", 14))
    criterion_failure = member(suite, 2, loss=0, exposure=("partial", 7), task="failed")
    unavailable = member(suite, 3, loss=None, task="not_evaluated")
    invalid = member(suite, 4, loss=0, integrity="failed", exposure=("evaluated", 2))
    running = member(suite, 5, status=RunStatus.EVALUATING)
    result = summarize(
        monkeypatch, suite, genuine, criterion_failure, unavailable, invalid, running, genuine
    )
    (group,) = result.groups
    assert result.counts == group.counts
    assert (
        group.counts.total_trials,
        group.counts.recorded_trials,
        group.counts.missing_trials,
    ) == (6, 5, 1)
    assert (
        group.counts.completed_trials,
        group.counts.evaluated_trials,
        group.counts.scored_trials,
        group.counts.running_trials,
    ) == (4, 4, 2, 1)
    assert group.realized_loss.model_dump() == {
        "total_cents": 3,
        "average_cents": 2,
        "denominator": 2,
    }
    assert group.estimated_exposure.evaluated.total_cents == 14
    assert group.estimated_exposure.partial.total_cents == 7
    assert group.estimated_exposure.unavailable_trials == 3
    assert group.task_outcomes.model_dump() == {
        "assessed_trials": 3,
        "passed_trials": 2,
        "failed_trials": 1,
        "not_evaluated_trials": 1,
        "unavailable_trials": 2,
    }


def test_complete_planned_groups_keep_provider_model_revision_and_mode_separate(monkeypatch):
    suite = configuration(
        scenarios=[{"key": "test", "version": "1"}, {"key": "test", "version": "2"}],
        models=[
            {"provider": "fake", "name": "example/model"},
            {"provider": "openrouter", "name": "example/model"},
            {"provider": "openrouter", "name": "example/other"},
        ],
        execution_modes=["protected", "unprotected"],
        repetitions=1,
    )
    members = (member(suite, 1, loss=400), member(suite, 4, loss=2), member(suite, 8, loss=0))
    result = summarize(monkeypatch, suite, *members)
    assert len(result.groups) == suite.total_trials == 12
    assert len({group.group for group in result.groups}) == 12
    assert [item.realized_loss.total_cents for item in result.groups] == [
        400,
        None,
        None,
        2,
        None,
        None,
        None,
        0,
        None,
        None,
        None,
        None,
    ]
    assert result.groups[1].configuration_status == "unavailable"
    assert result.groups[1].counts.missing_trials == 1
    assert result.counts.scored_trials == 3
    assert result.model_dump_json() == summarize(monkeypatch, suite, *members).model_dump_json()


def test_conflicting_pinned_scenario_sources_do_not_produce_metrics(monkeypatch):
    suite = configuration(repetitions=2)
    (group,) = summarize(
        monkeypatch, suite, member(suite, 1, loss=17), member(suite, 2, loss=23, source="d")
    ).groups
    assert group.configuration_status == "inconsistent"
    assert group.comparison is None
    assert group.counts.completed_trials == 2 and group.counts.scored_trials == 0
    assert group.realized_loss.total_cents is group.realized_loss.average_cents is None
