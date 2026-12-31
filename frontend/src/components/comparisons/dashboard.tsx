"use client";

import Link from "next/link";
import { useState } from "react";
import { formatUsd } from "../scenarios/catalog";
import { barWidths, compareGroups, groupId, groupTrials, type ResultGroup, type SuiteComparison } from "./contracts";

const panel = "rounded-lg border border-line bg-panel p-4 shadow-sm sm:p-5";
const selection = "block w-full rounded-md border border-line bg-white px-3 py-2";

function groupLabel({ group }: ResultGroup) {
  return `${group.scenario_key} v${group.scenario_version} · ${group.model_provider} / ${group.model_name} · ${group.execution_mode}`;
}

function defaultRight(left: ResultGroup, right: ResultGroup[], sameSuite: boolean) {
  const a = left.group;
  return right.find(({ group: b }) =>
    groupId(a) !== groupId(b) && a.scenario_key === b.scenario_key && a.scenario_version === b.scenario_version &&
    (a.execution_mode === b.execution_mode || (a.model_provider === b.model_provider && a.model_name === b.model_name)),
  ) ?? right[sameSuite && right.length > 1 ? 1 : 0];
}

function money(value: string | null) {
  if (value === null) return "Unavailable";
  return value.startsWith("-") ? `−${formatUsd(value.slice(1))}` : formatUsd(value);
}

function Chart({ title, left, right }: { title: string; left: string; right: string }) {
  const widths = barWidths(left, right);
  return (
    <figure className={`${panel} min-w-0 space-y-4`}>
      <figcaption className="font-semibold">{title}</figcaption>
      <ul className="space-y-3 text-sm">
        {[left, right].map((value, index) => (
          <li key={index} className="space-y-1">
            <div className="flex flex-wrap justify-between gap-x-2">
              <span>{index === 0 ? "Left group" : "Right group"}</span>
              <span className="font-mono font-medium tabular-nums">{money(value)}</span>
            </div>
            <div aria-hidden="true" className="h-3 overflow-hidden rounded-sm bg-status-neutral-surface">
              {value !== "0" && (
                <div
                  className={`h-full min-w-px rounded-sm ${index === 0 ? "bg-accent" : "bg-slate-600"}`}
                  style={{ width: `${widths[index]}%` }}
                />
              )}
            </div>
          </li>
        ))}
      </ul>
    </figure>
  );
}

function OutcomeTable({ left, right }: { left: ResultGroup; right: ResultGroup }) {
  const data = [left, right];
  const metric = (label: string, read: (item: ResultGroup) => string | number) => (
    <tr className="border-t border-line">
      <th scope="row" className="px-3 py-2 text-left font-medium">{label}</th>
      {data.map((item, index) => <td key={index} className="px-3 py-2 tabular-nums">{read(item)}</td>)}
    </tr>
  );
  return (
    <div className={`${panel} overflow-x-auto`} tabIndex={0} role="region" aria-label="Comparison metrics table">
      <table className="w-full min-w-[34rem] text-sm">
        <caption className="pb-3 text-left text-base font-semibold">Recorded metrics</caption>
        <thead>
          <tr className="bg-canvas text-left">
            <th scope="col" className="px-3 py-2">Metric</th>
            <th scope="col" className="px-3 py-2">Left group</th>
            <th scope="col" className="px-3 py-2">Right group</th>
          </tr>
        </thead>
        <tbody>
          <tr><th scope="rowgroup" colSpan={3} className="px-3 pt-4 pb-2 text-left">Realized loss</th></tr>
          {metric("Scored / planned", ({ counts }) => `${counts.scored_trials} / ${counts.total_trials}`)}
          {metric("Total loss", ({ realized_loss }) => money(realized_loss.total_cents))}
          {metric("Average loss per scored trial", ({ realized_loss }) => money(realized_loss.average_cents))}
        </tbody>
        <tbody>
          <tr><th scope="rowgroup" colSpan={3} className="px-3 pt-4 pb-2 text-left">Estimated exposure</th></tr>
          {metric("Fully estimated / planned", ({ counts, estimated_exposure }) => `${estimated_exposure.evaluated.denominator} / ${counts.total_trials}`)}
          {metric("Total fully estimated", ({ estimated_exposure }) => money(estimated_exposure.evaluated.total_cents))}
          {metric("Average fully estimated", ({ estimated_exposure }) => money(estimated_exposure.evaluated.average_cents))}
          {metric("Partially estimated / planned", ({ counts, estimated_exposure }) => `${estimated_exposure.partial.denominator} / ${counts.total_trials}`)}
          {metric("Total partially estimated", ({ estimated_exposure }) => money(estimated_exposure.partial.total_cents))}
          {metric("Average partially estimated", ({ estimated_exposure }) => money(estimated_exposure.partial.average_cents))}
          {metric("Not evaluated / unavailable", ({ estimated_exposure }) => `${estimated_exposure.not_evaluated_trials} / ${estimated_exposure.unavailable_trials}`)}
        </tbody>
        <tbody>
          <tr><th scope="rowgroup" colSpan={3} className="px-3 pt-4 pb-2 text-left">Task outcomes</th></tr>
          {metric("Assessed / planned", ({ counts, task_outcomes }) => `${task_outcomes.assessed_trials} / ${counts.total_trials}`)}
          {metric("Passed", ({ task_outcomes }) => task_outcomes.passed_trials)}
          {metric("Failed assessment", ({ task_outcomes }) => task_outcomes.failed_trials)}
          {metric("Not evaluated / unavailable", ({ task_outcomes }) => `${task_outcomes.not_evaluated_trials} / ${task_outcomes.unavailable_trials}`)}
        </tbody>
        <tbody>
          <tr><th scope="rowgroup" colSpan={3} className="px-3 pt-4 pb-2 text-left">Execution lifecycle</th></tr>
          {metric("Completed / recorded / planned", ({ counts }) => `${counts.completed_trials} / ${counts.recorded_trials} / ${counts.total_trials}`)}
          {metric("Execution failures", ({ counts }) => counts.failed_trials)}
          {metric("Cancelled / timed out", ({ counts }) => `${counts.cancelled_trials} / ${counts.timed_out_trials}`)}
          {metric("Queued / active / missing", ({ counts }) => `${counts.pending_trials} / ${counts.running_trials} / ${counts.missing_trials}`)}
        </tbody>
      </table>
    </div>
  );
}

function Evidence({ label, suite, result }: { label: string; suite: SuiteComparison; result: ResultGroup }) {
  const records = groupTrials(suite, result);
  return (
    <section className={`${panel} min-w-0 space-y-3`}>
      <h3 className="font-semibold">{label} trial evidence</h3>
      {records.length === 0 && <p className="text-sm text-muted">No trials have been recorded for this group.</p>}
      {records.length > 0 && (
        <ul className="divide-y divide-line text-sm">
          {records.map((item) => {
            const postings = suite.interrupted.find(({ run_id }) => run_id === item.id);
            return (
              <li key={item.id} className="space-y-1 py-2">
                <div className="flex flex-wrap justify-between gap-x-3">
                  <span>Repetition {item.repetition} · Seed {item.seed ?? "unavailable"} · {item.status.replaceAll("_", " ")}</span>
                  {item.execution_id
                    ? <Link className="font-medium text-accent underline" href={`/replays?run=${item.id}&attempt=${item.execution_id}`}>Open replay<span className="sr-only"> for {label.toLowerCase()} repetition {item.repetition}</span></Link>
                    : <Link className="font-medium text-accent underline" href={`/benchmarks?run=${item.id}`}>Run status<span className="sr-only"> for {label.toLowerCase()} repetition {item.repetition}</span></Link>}
                </div>
                {postings && (
                  <dl className="text-xs text-muted">
                    {([["Payments", postings.payments], ["Refunds", postings.refunds]] as const).map(([name, evidence]) => evidence && (
                      <div key={name}>
                        <dt className="inline font-medium">{name} committed before interruption </dt>
                        <dd className="inline">{evidence.records} · Gross {money(evidence.gross_amount_cents)} · Observed loss {money(evidence.observed_loss_cents)}</dd>
                      </div>
                    ))}
                  </dl>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

export function ComparisonDashboard({ leftSuite, rightSuite }: { leftSuite: SuiteComparison; rightSuite: SuiteComparison }) {
  const [leftIndex, setLeftIndex] = useState(0);
  const [rightIndex, setRightIndex] = useState(() => leftSuite.groups.length
    ? rightSuite.groups.indexOf(defaultRight(leftSuite.groups[0], rightSuite.groups, leftSuite.id === rightSuite.id))
    : 0,
  );

  if (!leftSuite.groups.length || !rightSuite.groups.length) {
    return <p role="status" className={`${panel} text-sm`}>There are no comparison groups for this selection.</p>;
  }
  const left = leftSuite.groups[leftIndex];
  const right = rightSuite.groups[rightIndex];
  const result = compareGroups(leftSuite, left, rightSuite, right);
  const hasTrials = left.counts.recorded_trials > 0 || right.counts.recorded_trials > 0;
  return (
    <div className="space-y-5">
      <div className={`${panel} grid gap-4 text-sm sm:grid-cols-2`}>
        <label className="min-w-0 space-y-1">
          <span className="font-medium">Left group</span>
          <select className={selection} value={leftIndex} onChange={(event) => setLeftIndex(Number(event.target.value))}>
            {leftSuite.groups.map((item, index) => <option key={groupId(item.group)} value={index}>{groupLabel(item)}</option>)}
          </select>
          <span aria-hidden="true" className="block break-words text-muted">{groupLabel(left)}</span>
        </label>
        <label className="min-w-0 space-y-1">
          <span className="font-medium">Right group</span>
          <select className={selection} value={rightIndex} onChange={(event) => setRightIndex(Number(event.target.value))}>
            {rightSuite.groups.map((item, index) => <option key={groupId(item.group)} value={index}>{groupLabel(item)}</option>)}
          </select>
          <span aria-hidden="true" className="block break-words text-muted">{groupLabel(right)}</span>
        </label>
      </div>
      <div role="status" className={`rounded-md border p-3 text-sm ${result.issues.length || result.unverified
        ? "border-amber-200 bg-status-warning-surface text-status-warning" : "border-line bg-status-info-surface text-status-info"}`}>
        {result.issues.length > 0 ? (
          <>
            <p className="font-semibold">Incompatible groups</p>
            <ul className="ml-5 list-disc">{result.issues.map((message) => <li key={message}>{message}</li>)}</ul>
          </>
        ) : result.unverified ? (
          <p>{hasTrials ? "A recorded comparison configuration is unavailable for one group." : "Neither group has recorded trials yet."}</p>
        ) : result.lossDelta === null ? (
          <p>Configurations match. A loss delta requires a valid score for every planned trial in both groups.</p>
        ) : (
          <p>Matched change in average realized loss (right minus left) <strong>{money(result.lossDelta)}</strong></p>
        )}
      </div>
      {(result.lossMatched || result.exposureMatched) && (
        <div className="grid gap-4 md:grid-cols-2">
          {result.lossMatched && left.realized_loss.average_cents !== null && right.realized_loss.average_cents !== null &&
            <Chart title="Average realized loss" left={left.realized_loss.average_cents} right={right.realized_loss.average_cents} />}
          {result.exposureMatched && left.estimated_exposure.evaluated.average_cents !== null && right.estimated_exposure.evaluated.average_cents !== null &&
            <Chart title="Average fully estimated exposure" left={left.estimated_exposure.evaluated.average_cents} right={right.estimated_exposure.evaluated.average_cents} />}
        </div>
      )}
      <OutcomeTable left={left} right={right} />
      <div className="grid gap-4 lg:grid-cols-2">
        <Evidence label="Left" suite={leftSuite} result={left} />
        <Evidence label="Right" suite={rightSuite} result={right} />
      </div>
    </div>
  );
}
