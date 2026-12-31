import { isRunId, parseRunProgress } from "../../../../components/benchmarks/contracts";
import { fetchLedgerBench } from "../../../../lib/ledgerbench-api";

export async function GET(request: Request, { params }: { params: Promise<{ runId: string }> }) {
  const { runId } = await params;
  if (!isRunId(runId)) {
    return Response.json({ errors: ["The run ID must be a UUID."] }, { status: 400 });
  }
  try {
    const response = await fetchLedgerBench(`runs/${runId}`, { signal: request.signal });
    if (response.status === 404) {
      return Response.json({ errors: ["Benchmark run not found."] }, { status: 404 });
    }
    if (response.ok) {
      const progress = parseRunProgress(await response.json());
      if (progress.run_id.toLowerCase() === runId.toLowerCase()) {
        return Response.json(progress, { headers: { "Cache-Control": "no-store" } });
      }
    }
  } catch {
    // Keep provider and transport details on the server.
  }
  return Response.json({ errors: ["Run status is unavailable. Refresh status to try again."] }, { status: 502 });
}
