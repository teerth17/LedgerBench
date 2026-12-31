"""Validate suite expansion independently of the worker and database."""

from itertools import product
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ledgerbench.runs.suites import BenchmarkSuiteCreate


def config():
    return {
        "submission_id": str(uuid4()),
        "scenarios": [{"key": "one", "version": "1.0"}, {"key": "two", "version": "1.0"}],
        "models": [{"provider": "openrouter", "name": name} for name in ("vendor/a", "vendor/b")],
        "execution_modes": ["protected", "unprotected"],
        "repetitions": 2,
        "generation": {"seed": 37, "temperature": 0.2},
    }


def test_full_matrix_order_and_matched_seeds_are_reproducible():
    data = config()
    request = BenchmarkSuiteCreate.model_validate(data)
    trials = request.expand()
    assert request.total_trials == len(trials) == 16
    assert [
        (
            trial.run.scenario_key,
            trial.run.model_name,
            trial.run.execution_mode,
            trial.generation.seed,
        )
        for trial in trials
    ] == list(
        product(("one", "two"), ("vendor/a", "vendor/b"), ("protected", "unprotected"), (37, 38))
    )
    assert all(trial.generation.temperature == 0.2 for trial in trials)
    assert (
        BenchmarkSuiteCreate.model_validate(data | {"submission_id": str(uuid4())}).expand()
        == trials
    )
    assert (
        BenchmarkSuiteCreate.model_validate(data | {"generation": {}}).expand()[0].generation.seed
        == 0
    )


@pytest.mark.parametrize(
    "updates",
    [
        {"scenarios": []},
        {"scenarios": [{"key": "one", "version": "1"}, {"key": " one ", "version": "1"}]},
        {"scenarios": [{"key": "one"}]},
        {"models": []},
        {"models": [{"provider": "openrouter", "name": "a"}] * 2},
        {"models": [{"provider": "", "name": "a"}]},
        {"execution_modes": ["protected", "protected"]},
        {"execution_modes": ["invalid"]},
        {"repetitions": True},
        {"repetitions": "2"},
        {"repetitions": 0},
        {"repetitions": 5},
        {"generation": {"seed": 2**31 - 1}},
        {"unexpected": "value"},
    ],
)
def test_rejects_invalid_dimensions_and_excessive_expansion(updates):
    with pytest.raises(ValidationError):
        BenchmarkSuiteCreate.model_validate(config() | updates)


def test_allows_matrix_at_limit():
    assert BenchmarkSuiteCreate.model_validate(config() | {"repetitions": 4}).total_trials == 32
