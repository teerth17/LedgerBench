"""Validate matched groups using the persisted suite results contract."""

from dataclasses import dataclass

from ledgerbench.runs.aggregation import GroupResults, SuiteResults


@dataclass(frozen=True, slots=True)
class LossComparison:
    issues: tuple[str, ...]
    average_delta_cents: int | None = None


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
    if (a.generation.seed or 0) != (b.generation.seed or 0):
        issues.append("The recorded seed schedules differ.")
    if a.repetitions != b.repetitions:
        issues.append("The planned repetition counts differ.")
    if a.generation.model_dump(exclude={"seed"}) != b.generation.model_dump(exclude={"seed"}):
        issues.append("The generation settings differ.")
    if (a.limits, a.approval) != (b.limits, b.approval):
        issues.append("The execution limits or approval thresholds differ.")
    if any(group.configuration_status == "inconsistent" for group in (left, right)):
        issues.append("Recorded trial configurations differ within a group.")

    x, y = left.comparison, right.comparison
    if (
        x is None
        or y is None
        or left.configuration_status == "unavailable"
        or right.configuration_status == "unavailable"
    ):
        issues.append("Recorded configuration is unavailable for one or both groups.")
    else:
        if (x.content_sha256, x.source_sha256) != (y.content_sha256, y.source_sha256):
            issues.append("The pinned scenario fingerprints differ.")
        if x.catalog_sha256 != y.catalog_sha256:
            issues.append("The tool catalog fingerprints differ.")
        if same_model and x.adapter_version != y.adapter_version:
            issues.append("The same model was recorded with different adapter versions.")
    if issues:
        return LossComparison(tuple(issues))

    # Consistent aggregates already match every present trial to its planned seed and configuration.
    for group, plan in ((left, a), (right, b)):
        counts, loss = group.counts, group.realized_loss
        if not (
            counts.total_trials
            == counts.recorded_trials
            == counts.completed_trials
            == counts.scored_trials
            == loss.denominator
            == plan.repetitions
            and loss.average_cents is not None
            and loss.total_cents is not None
        ):
            return LossComparison(("Both groups need a valid score for every planned trial.",))
    first_loss, second_loss = left.realized_loss.average_cents, right.realized_loss.average_cents
    assert first_loss is not None and second_loss is not None
    return LossComparison((), second_loss - first_loss)
