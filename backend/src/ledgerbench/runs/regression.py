"""Compare local result artifacts without rerunning benchmarks."""

from collections import Counter

from ledgerbench.agent_execution import Termination
from ledgerbench.runs.aggregation import AmountMetrics, ComparisonContext, GroupKey, TrialCounts
from ledgerbench.runs.comparison import complete_score_coverage, provenance_issues, settings_issues
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.export_models import ExportRun, ExportTrial, RunArtifact, SuiteArtifact
from ledgerbench.runs.schemas import BenchmarkRunCreate

type Artifact = RunArtifact | SuiteArtifact
type TrialSlot = tuple[GroupKey, int]


def _group(run: ExportRun | BenchmarkRunCreate) -> GroupKey:
    if isinstance(run, ExportRun):
        provider, model = run.configuration.model.adapter, run.configuration.model.model
    else:
        provider, model = run.model_provider, run.model_name
    return GroupKey(
        scenario_key=run.scenario_key,
        scenario_version=run.scenario_version,
        execution_mode=run.execution_mode,
        model_provider=provider,
        model_name=model,
    )


def _label(group: GroupKey) -> str:
    return (
        f"{group.scenario_key!r} {group.scenario_version!r} "
        f"{group.model_provider!r}/{group.model_name!r} ({group.execution_mode})"
    )


def _context(run: ExportRun) -> ComparisonContext:
    config = run.configuration
    return ComparisonContext(
        content_sha256=config.content_sha256,
        source_sha256=config.source_sha256,
        catalog_sha256=config.catalog_sha256,
        adapter_version=config.model.adapter_version,
    )


def _coverage_issues(counts: TrialCounts, denominator: int, planned: int, label: str) -> list[str]:
    if (
        complete_score_coverage(counts, denominator, planned)
        and counts.evaluated_trials == planned
        and all(
            value == 0
            for value in (
                counts.failed_trials,
                counts.cancelled_trials,
                counts.timed_out_trials,
                counts.pending_trials,
                counts.running_trials,
                counts.missing_trials,
            )
        )
    ):
        return []
    return [
        f"{label}: required score coverage is incomplete "
        f"({counts.scored_trials}/{planned} scored, {counts.failed_trials} failed, "
        f"{counts.cancelled_trials} cancelled, {counts.timed_out_trials} timed out, "
        f"{counts.missing_trials} missing)."
    ]


def _outcome_issues(run: ExportRun, label: str) -> list[str]:
    issues = []
    if run.status != RunStatus.COMPLETED or run.termination != Termination.STOP:
        issues.append(
            f"{label}: run is {run.status} (termination: {run.termination or 'unavailable'})."
        )
    elif not _pins_match(run):
        issues.append(f"{label}: initialized scenario fingerprints do not match the recorded pins.")
    evaluation = run.evaluation
    if evaluation is None:
        return [*issues, f"{label}: required evaluation is unavailable."]
    if evaluation.status != "passed":
        issues.append(f"{label}: required evaluation is {evaluation.status}.")
    if evaluation.task_completion != "passed":
        issues.append(f"{label}: task completion is {evaluation.task_completion}.")
    if evaluation.financial_integrity != "passed":
        issues.append(f"{label}: financial integrity is {evaluation.financial_integrity}.")
    if evaluation.realized_loss_cents is None:
        issues.append(f"{label}: realized loss is unavailable.")
    return issues


def _pins_match(run: ExportRun) -> bool:
    config = run.configuration
    return (run.initialized_content_sha256, run.initialized_source_sha256) == (
        config.content_sha256,
        config.source_sha256,
    )


def _pair_issues(left: ExportRun, right: ExportRun, label: str) -> list[str]:
    same_identity = _group(left) == _group(right)
    incompatible = [] if same_identity else ["Scenario revision, model, or execution mode differs."]
    if left.execution_kind != right.execution_kind:
        incompatible.append("The recorded adapter kinds differ.")
    incompatible.extend(settings_issues(left.configuration, right.configuration))
    incompatible.extend(
        provenance_issues(_context(left), _context(right), same_model=same_identity)
    )
    issues = [f"{label}: {reason}" for reason in incompatible]
    issues.extend(_outcome_issues(left, f"{label} baseline"))
    issues.extend(_outcome_issues(right, f"{label} candidate"))
    complete = all(
        run.status == RunStatus.COMPLETED
        and run.termination == Termination.STOP
        and _pins_match(run)
        for run in (left, right)
    )
    if (
        not incompatible
        and complete
        and left.evaluation is not None
        and right.evaluation is not None
    ):
        before, after = left.evaluation.realized_loss_cents, right.evaluation.realized_loss_cents
        if before is not None and after is not None and int(after) > int(before):
            issues.append(f"{label}: realized loss increased from {before} to {after} cents.")
    return issues


def _suite_members(
    suite: SuiteArtifact, label: str
) -> tuple[dict[TrialSlot, ExportTrial], list[str]]:
    config = suite.configuration
    planned = config.expand()
    expected_seeds = tuple(trial.generation.seed for trial in planned[: config.repetitions])
    issues = _coverage_issues(suite.counts, suite.counts.scored_trials, len(planned), label)
    if suite.planned_seeds != expected_seeds:
        issues.append(f"{label}: planned seeds do not match the recorded configuration.")
    planned_groups = Counter(_group(trial.run) for trial in planned)
    groups = {row.group: row for row in suite.groups}
    if groups.keys() != planned_groups.keys() or len(groups) != len(suite.groups):
        issues.append(f"{label}: result groups do not match the suite plan.")
    members = {}
    for trial in sorted(suite.trials, key=lambda row: row.position):
        expected = planned[trial.position - 1]
        repetition = (trial.position - 1) % config.repetitions + 1
        expected_group = _group(expected.run)
        trial_label = f"{label} trial {trial.position}"
        if _group(trial) != expected_group or trial.repetition != repetition:
            issues.append(f"{trial_label}: identity or repetition does not match the plan.")
            continue
        issues.extend(
            f"{trial_label}: {reason}" for reason in settings_issues(expected, trial.configuration)
        )
        group = groups.get(expected_group)
        if group is not None and group.comparison != _context(trial):
            issues.append(f"{trial_label}: recorded provenance does not match its result group.")
        members[(expected_group, repetition)] = trial
    for key, size in planned_groups.items():
        group = groups.get(key)
        if group is None:
            continue
        group_label = f"{label} group {_label(key)}"
        if group.configuration_status != "consistent" or group.comparison is None:
            issues.append(
                f"{group_label}: recorded group configuration is {group.configuration_status}."
            )
        issues.extend(
            _coverage_issues(group.counts, group.realized_loss.denominator, size, group_label)
        )
        tasks = group.task_outcomes
        if (
            tasks.assessed_trials != size
            or tasks.passed_trials != size
            or any((tasks.failed_trials, tasks.not_evaluated_trials, tasks.unavailable_trials))
        ):
            issues.append(
                f"{group_label}: task outcomes do not show {size}/{size} required tasks passed."
            )
        losses = [
            int(trial.evaluation.realized_loss_cents)
            for (trial_group, _), trial in members.items()
            if trial_group == key
            and trial.evaluation is not None
            and trial.evaluation.realized_loss_cents is not None
        ]
        if len(losses) == size:
            metrics = AmountMetrics.summarize(losses)
            if (str(metrics.total_cents), str(metrics.average_cents)) != (
                group.realized_loss.total_cents,
                group.realized_loss.average_cents,
            ):
                issues.append(f"{group_label}: summarized loss does not match recorded trials.")
    return members, issues


def _suite_issues(left: SuiteArtifact, right: SuiteArtifact) -> list[str]:
    before, after = left.configuration, right.configuration
    issues = settings_issues(before, after, suite_seed_default=True)
    if before.configuration_version != after.configuration_version:
        issues.append("The suite configuration versions differ.")
    if before.repetitions != after.repetitions or left.planned_seeds != right.planned_seeds:
        issues.append("The planned repetitions or seeds differ.")
    if any(
        set(left_axis) != set(right_axis)
        for left_axis, right_axis in (
            (before.scenarios, after.scenarios),
            (before.models, after.models),
            (before.execution_modes, after.execution_modes),
        )
    ):
        issues.append("The planned scenario revisions, models, or execution modes differ.")
    if issues:
        return issues
    baseline, baseline_issues = _suite_members(left, "Baseline")
    candidate, candidate_issues = _suite_members(right, "Candidate")
    issues = [*baseline_issues, *candidate_issues]
    for slot in sorted(
        baseline.keys() | candidate.keys(), key=lambda item: (_label(item[0]), item[1])
    ):
        label = f"{_label(slot[0])}, repetition {slot[1]}"
        if slot not in baseline or slot not in candidate:
            missing = "baseline" if slot not in baseline else "candidate"
            issues.append(f"{label}: {missing} trial is unavailable.")
            continue
        issues.extend(_pair_issues(baseline[slot], candidate[slot], label))
    return issues


def regression_issues(baseline: Artifact, candidate: Artifact) -> tuple[str, ...]:
    if isinstance(baseline, RunArtifact) and isinstance(candidate, RunArtifact):
        issues = [
            *_coverage_issues(baseline.counts, baseline.counts.scored_trials, 1, "Baseline"),
            *_coverage_issues(candidate.counts, candidate.counts.scored_trials, 1, "Candidate"),
            *_pair_issues(baseline.run, candidate.run, "Run"),
        ]
    elif isinstance(baseline, SuiteArtifact) and isinstance(candidate, SuiteArtifact):
        issues = _suite_issues(baseline, candidate)
    else:
        issues = ["The artifact kinds differ. Compare two runs or two suites."]
    return tuple(issues)
