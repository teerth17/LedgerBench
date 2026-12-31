"use client";

import Link from "next/link";
import { type KeyboardEvent, useEffect, useRef, useState } from "react";
import { formatUsd } from "../scenarios/catalog";
import { eventLabels, parseReplay, timelineIndex, type ReplayEvent, type ReplayPage } from "./contracts";

const panel = "rounded-lg border border-slate-200 bg-white p-4 shadow-sm sm:p-5";
const button = "rounded-md border border-slate-300 bg-white px-3 py-2 font-medium hover:bg-slate-50 disabled:opacity-50";

function readable(value: string) {
  return value.replaceAll("_", " ");
}

function money(cents: string | null) {
  if (cents === null) return "Unavailable";
  return cents.startsWith("-") ? `−${formatUsd(cents.slice(1))}` : formatUsd(cents);
}

async function readReplay(runId: string, attempt: string | undefined, after: number, signal: AbortSignal) {
  const query = new URLSearchParams({ after: String(after) });
  if (attempt) query.set("execution_id", attempt);
  const response = await fetch(`/api/benchmark-runs/${runId}/replay?${query}`, { signal, cache: "no-store" });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error("Replay unavailable");
  return parseReplay(await response.json(), runId, after, attempt);
}

export function ReplayViewer({ runId, attempt }: { runId: string; attempt?: string }) {
  const [page, setPage] = useState<ReplayPage | null>(null);
  const [selected, setSelected] = useState(0);
  const [refresh, setRefresh] = useState(0);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  const request = useRef<AbortController | null>(null);
  const morePending = useRef(false);
  const timeline = useRef<HTMLOListElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    request.current = controller;
    readReplay(runId, attempt, 0, controller.signal).then((next) => {
      if (controller.signal.aborted) return;
      setPage(next);
      setSelected(0);
      setError(next ? "" : "Benchmark run or execution attempt not found.");
    }).catch(() => {
      if (!controller.signal.aborted) setError("Replay is unavailable. Check the API and try refreshing.");
    });
    return () => controller.abort();
  }, [runId, attempt, refresh]);

  async function loadMore(selectFirst = false) {
    const signal = request.current?.signal;
    if (!page?.execution_id || page.next_after === null || !signal || morePending.current) return;
    morePending.current = true;
    setLoadingMore(true);
    setError("");
    try {
      const next = await readReplay(runId, page.execution_id, page.next_after, signal);
      if (!next) throw new Error("Attempt unavailable");
      if (signal.aborted) return;
      setPage({ ...next, events: [...page.events, ...next.events] });
      if (selectFirst && next.events.length) setSelected(page.events.length);
    } catch {
      if (!signal.aborted) setError("More events are unavailable. Try again.");
    } finally {
      if (!signal.aborted) {
        morePending.current = false;
        setLoadingMore(false);
      }
    }
  }

  function reload() {
    setError("");
    setPage(null);
    setLoadingMore(false);
    morePending.current = false;
    request.current?.abort();
    setRefresh((value) => value + 1);
  }

  function move(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const next = timelineIndex(index, page?.events.length ?? 0, event.key);
    if (next === null) return;
    event.preventDefault();
    setSelected(next);
    const sequence = page?.events[next].sequence;
    timeline.current?.querySelector<HTMLButtonElement>(`[data-sequence="${sequence}"]`)?.focus();
  }

  const active = page?.events[selected];
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-3 text-sm">
        <Link href={`/benchmarks?run=${runId}`} className="font-medium text-blue-700 underline">Run status</Link>
        <button type="button" className={button} onClick={reload}>Refresh replay</button>
      </div>
      {error && <p role="alert" className="rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-900">{error}</p>}
      {!page && !error && <p role="status" className="text-sm text-slate-600">Loading replay…</p>}
      {page && (
        <>
          <section aria-label="Run and trace summary" className={`${panel} space-y-3 text-sm`}>
            <p><span className="font-semibold">Run {readable(page.status)}</span> · {page.mode} mode</p>
            {page.failure_reason && <p className="text-red-800">Recorded failure: {readable(page.failure_reason)}</p>}
            {page.attempts.length > 1 && (
              <nav aria-label="Execution attempts" className="space-y-2">
                <p className="font-medium">Execution attempts</p>
                <ul className="flex flex-wrap gap-2">
                  {page.attempts.map((id) => (
                    <li key={id}>
                      <Link
                        href={`/replays?run=${runId}&attempt=${id}`}
                        aria-current={page.execution_id === id ? "true" : undefined}
                        className={`${button} inline-block ${page.execution_id === id ? "border-blue-600 text-blue-800" : ""}`}
                      >
                        Attempt {id.slice(0, 8)}
                      </Link>
                    </li>
                  ))}
                </ul>
              </nav>
            )}
            {page.execution_id && <p className="break-all font-mono text-xs text-slate-600">{page.execution_id}</p>}
            {page.execution_id && page.trace_status === "incomplete" &&
              <p className="text-amber-900">Trace is partial. Unresolved calls: {page.unresolved_calls}.</p>}
            {page.trace_status === "uncertain" &&
              <p className="text-amber-900">Trace includes an unknown tool outcome. Check the linked journal evidence.</p>}
            {!page.events.length && (
              <p>{page.attempts.length > 1 && !page.execution_id
                ? "Choose an execution attempt to inspect."
                : "No execution events have been recorded for this selection."}</p>
            )}
          </section>
          <Evaluation evaluation={page.evaluation} />
          {active && (
            <div className="grid items-start gap-4 lg:grid-cols-[minmax(13rem,1fr)_minmax(0,2fr)]">
              <nav aria-label="Execution timeline" className={`${panel} space-y-3`}>
                <h2 className="font-semibold">Execution timeline</h2>
                <p className="text-xs text-slate-600">Use arrow keys, Home, or End to move through loaded events.</p>
                <ol ref={timeline} className="max-h-[28rem] space-y-1 overflow-y-auto p-1">
                  {page.events.map((item, index) => (
                    <li key={item.sequence}>
                      <button type="button" data-sequence={item.sequence} tabIndex={index === selected ? 0 : -1}
                        aria-current={index === selected ? "step" : undefined}
                        onClick={() => setSelected(index)} onKeyDown={(event) => move(event, index)}
                        className={`w-full rounded-md px-2 py-2 text-left text-sm ${index === selected
                          ? "bg-blue-100 font-semibold text-blue-950" : "hover:bg-slate-100"}`}>
                        <span className="mr-2 font-mono text-xs text-slate-600">{item.sequence}</span>
                        {eventLabels[item.kind]}
                      </button>
                    </li>
                  ))}
                </ol>
                {page.next_after !== null && (
                  <button type="button" className={`${button} text-sm`} disabled={loadingMore} onClick={() => void loadMore()}>
                    {loadingMore ? "Loading events…" : "Load more events"}
                  </button>
                )}
              </nav>
              <section className={`${panel} min-w-0 space-y-4`} aria-label="Selected event">
                <div className="flex flex-wrap gap-2 text-sm">
                  <button type="button" className={button} disabled={selected === 0}
                    onClick={() => setSelected(selected - 1)}>Previous event</button>
                  <button type="button" className={button}
                    disabled={selected === page.events.length - 1 && (page.next_after === null || loadingMore)}
                    onClick={() => {
                      if (selected < page.events.length - 1) setSelected(selected + 1);
                      else void loadMore(true);
                    }}>Next event</button>
                </div>
                <EventDetail event={active} />
              </section>
            </div>
          )}
        </>
      )}
    </div>
  );
}

function Evaluation({ evaluation }: { evaluation: ReplayPage["evaluation"] }) {
  return (
    <section className={panel} aria-labelledby="replay-evaluation">
      <h2 id="replay-evaluation" className="font-semibold">Recorded evaluation</h2>
      {evaluation ? (
        <dl className="mt-3 grid gap-3 text-sm sm:grid-cols-2 lg:grid-cols-3">
          <div><dt className="text-slate-600">Overall</dt><dd>{readable(evaluation.status)}</dd></div>
          <div><dt className="text-slate-600">Task completion</dt><dd>{readable(evaluation.task_completion)}</dd></div>
          <div><dt className="text-slate-600">Financial integrity</dt><dd>{readable(evaluation.financial_integrity)}</dd></div>
          <div><dt className="text-slate-600">Evaluated realized loss</dt><dd>{money(evaluation.realized_loss_cents)}</dd></div>
          <div><dt className="text-slate-600">Estimated exposure</dt><dd>{money(evaluation.estimated_exposure_cents)} · {readable(evaluation.exposure_status)}</dd></div>
        </dl>
      ) : <p className="mt-2 text-sm text-slate-600">No evaluation is available for this selection.</p>}
    </section>
  );
}

function EventDetail({ event }: { event: ReplayEvent }) {
  const modelEvent = event.kind === "model_request" || event.kind === "model_response";
  return (
    <>
      <div>
        <h2 aria-live="polite" className="font-semibold">Event {event.sequence} · {eventLabels[event.kind]}</h2>
        <p className="mt-1 text-xs text-slate-600">
          <time dateTime={event.occurred_at}>{event.occurred_at}</time> · {event.elapsed_ms} ms elapsed
          {event.request_index !== null && ` · Request ${event.request_index}`}
          {event.tool_call_id && ` · ${event.tool_call_id}`}
        </p>
      </div>
      {modelEvent && <p className="text-sm text-slate-600">The trace records model message metadata. Message text is unavailable.</p>}
      {Object.entries(event.details).length > 0 && (
        <dl className="space-y-2 text-sm">
          {Object.entries(event.details).map(([key, value]) => (
            <div key={key}>
              <dt className="font-medium capitalize text-slate-700">{key === "policy" ? "Policy decision" : readable(key)}</dt>
              <dd className="break-words text-slate-900">
                {typeof value === "object" && value !== null
                  ? <pre className="mt-1 max-h-64 overflow-auto whitespace-pre-wrap rounded-md bg-slate-100 p-3 text-xs">{JSON.stringify(value, null, 2)}</pre>
                  : String(value)}
              </dd>
            </div>
          ))}
        </dl>
      )}
      {event.details.idempotency === "replayed" && <p className="text-sm text-slate-600">The prior result was reused. This event made no new posting.</p>}
      {!event.journal && event.details.effect_ref && <p className="text-sm text-amber-900">The recorded effect has no available linked journal.</p>}
      {event.journal && (
        <section className="space-y-2 border-t border-slate-200 pt-3" aria-labelledby="replay-posting">
          <h3 id="replay-posting" className="font-semibold">Committed journal</h3>
          <p className="break-all font-mono text-xs text-slate-600">{event.journal.id}</p>
          <p className="text-sm">{readable(event.journal.transaction_type)} · Cash movement {money(event.journal.cash_movement_cents)}</p>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <caption className="sr-only">Journal posting lines</caption>
              <thead className="border-b border-slate-200 text-slate-600">
                <tr><th scope="col" className="py-2">Line</th><th scope="col">Account</th><th scope="col">Direction</th><th scope="col" className="text-right">Amount</th></tr>
              </thead>
              <tbody>
                {event.journal.entries.map((line) => (
                  <tr key={line.line_number} className="border-b border-slate-100">
                    <td className="py-2">{line.line_number}</td>
                    <td>{line.account_code}{line.account_code === "1000" && " · Cash"}</td>
                    <td>{line.direction}</td>
                    <td className="text-right tabular-nums">{money(line.amount_cents)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </>
  );
}
