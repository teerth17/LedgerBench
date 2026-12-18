"""Measured budgets for pure examples and PostgreSQL sequences."""

from dataclasses import dataclass
from datetime import timedelta

from hypothesis import settings


@dataclass(frozen=True)
class IntegrityBudget:
    pure_examples: int
    database_examples: int
    stateful_examples: int
    stateful_steps: int
    history_size: int


PROFILES = {
    "ledger-dev": IntegrityBudget(50, 5, 6, 12, 4),
    "ledger-ci": IntegrityBudget(100, 8, 9, 16, 6),
    "ledger-extended": IntegrityBudget(250, 16, 18, 30, 12),
}


def configure_profiles() -> None:
    for name, budget in PROFILES.items():
        settings.register_profile(
            name,
            max_examples=budget.pure_examples,
            stateful_step_count=budget.stateful_steps,
            print_blob=True,
        )
    settings.load_profile("ledger-dev")


def current_budget() -> IntegrityBudget:
    return PROFILES.get(settings.get_current_profile_name(), PROFILES["ledger-dev"])


def database_settings(max_examples: int) -> settings:
    # Examples include schema migration and several independently committed transactions.
    return settings(max_examples=max_examples, deadline=timedelta(seconds=60))
