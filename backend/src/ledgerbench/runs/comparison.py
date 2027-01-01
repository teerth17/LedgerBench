"""Validate matched groups using the persisted suite results contract."""

from dataclasses import dataclass

from ledgerbench.runs.aggregation import ComparisonContext, GroupResults, SuiteResults, TrialCounts
from ledgerbench.runs.trials import TrialSettings


@dataclass(frozen=True, slots=True)
class LossComparison:
    issues: tuple[str, ...]
    average_delta_cents: int | None = None


def settings_issues(
    left: TrialSettings, right: TrialSettings, *, suite_seed_default: bool = False
) -> list[str]:
    issues = []
    left_seed, right_seed = left.generation.seed, right.generation.seed
    if suite_seed_default:
        left_seed, right_seed = left_seed or 0, right_seed or 0
    if left_seed != right_seed:
        issues.append("The recorded seed schedules differ.")
    if left.generation.model_dump(exclude={"seed"}) != right.generation.model_dump(
        exclude={"seed"}
    ):
        issues.append("The generation settings differ.")
    if (left.limits, left.approval) != (right.limits, right.approval):
        issues.append("The execution limits or approval thresholds differ.")
    return issues


def provenance_issues(
    left: ComparisonContext | None, right: ComparisonContext | None, *, same_model: bool
) -> list[str]:
    if left is None or right is None:
        return ["Recorded configuration is unavailable for one or both groups."]
    issues = []
    if (left.content_sha256, left.source_sha256) != (right.content_sha256, right.source_sha256):
        issues.append("The pinned scenario fingerprints differ.")
    if left.catalog_sha256 != right.catalog_sha256:
        issues.append("The tool catalog fingerprints differ.")
    if same_model and left.adapter_version != right.adapter_version:
        issues.append("The same model was recorded with different adapter versions.")
    return issues


def complete_score_coverage(counts: TrialCounts, denominator: int, planned: int) -> bool:
    return (
        counts.total_trials
        == counts.recorded_trials
        == counts.completed_trials
        == counts.scored_trials
        == denominator
        == planned
    )


def compare_loss(
    left_suite: SuiteResults, left: GroupResults, right_suite: SuiteResults, right: GroupResults
) -> LossComparison:
    first, second = left.group, right.group
    a, b = left_suite.configuration, right_suite.configuration
    same_model = (first.model_provider, first.model_name) == (
        second.model_provider,
        second.model_name,
    )
    issues = []
    if left_suite.suite_id == right_suite.suite_id and first == second:
        issues.append("Select two distinct groups.")
    if (first.scenario_key, first.scenario_version) != (
        second.scenario_key,
        second.scenario_version,
    ):
        issues.append("The scenario or revision differs.")
    if not same_model and first.execution_mode != second.execution_mode:
        issues.append("Both model and execution mode change. Keep one fixed.")
    if a.configuration_version != b.configuration_version:
        issues.append("The suite configuration versions differ.")
    if a.repetitions != b.repetitions:
        issues.append("The planned repetition counts differ.")
    issues.extend(settings_issues(a, b, suite_seed_default=True))
    if any(group.configuration_status == "inconsistent" for group in (left, right)):
        issues.append("Recorded trial configurations differ within a group.")

    issues.extend(
        provenance_issues(
            None if left.configuration_status == "unavailable" else left.comparison,
            None if right.configuration_status == "unavailable" else right.comparison,
            same_model=same_model,
        )
    )
    if issues:
        return LossComparison(tuple(issues))

    # Consistent aggregates already match every present trial to its planned seed and configuration.
    for group, plan in ((left, a), (right, b)):
        counts, loss = group.counts, group.realized_loss
        if not (
            complete_score_coverage(counts, loss.denominator, plan.repetitions)
            and loss.average_cents is not None
            and loss.total_cents is not None
        ):
            return LossComparison(("Both groups need a valid score for every planned trial.",))
    first_loss, second_loss = left.realized_loss.average_cents, right.realized_loss.average_cents
    assert first_loss is not None and second_loss is not None
    return LossComparison((), second_loss - first_loss)
