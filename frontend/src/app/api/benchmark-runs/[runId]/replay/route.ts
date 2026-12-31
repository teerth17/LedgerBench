import { isRunId } from "../../../../../components/benchmarks/contracts";
import { fetchLedgerBench } from "../../../../../lib/ledgerbench-api";

export async function GET(request: Request, { params }: { params: Promise<{ runId: string }> }) {
  const { runId } = await params;
  const query = new URL(request.url).searchParams;
  const attempt = query.get("execution_id");
  const after = query.get("after") ?? "0";
  if (!isRunId(runId) || (attempt !== null && !isRunId(attempt)) ||
    !/^[0-9]{1,10}$/.test(after) || Number(after) > 2147483647) {
    return new Response(null, { status: 400 });
  }
  const search = new URLSearchParams({ after });
  if (attempt) search.set("execution_id", attempt);
  try {
    const response = await fetchLedgerBench(`runs/${runId}/replay`, { query: search, signal: request.signal });
    if (response.status === 404) return new Response(null, { status: 404 });
    if (response.ok) {
      return new Response(response.body, {
        headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
      });
    }
  } catch {
    // The browser receives a generic read failure.
  }
  return new Response(null, { status: 502 });
}
