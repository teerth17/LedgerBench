import { backendErrors, runIdFromResponse } from "../../../components/benchmarks/contracts";
import { fetchLedgerBench } from "../../../lib/ledgerbench-api";

function rejected(errors: string[], status: number, unconfirmed = false) {
  return Response.json({ errors, unconfirmed }, { status });
}

export async function POST(request: Request) {
  if (request.headers.get("content-type")?.split(";", 1)[0] !== "application/json") {
    return rejected(["Benchmark requests must use JSON."], 415);
  }
  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return rejected(["The benchmark configuration is invalid JSON."], 400);
  }
  try {
    const response = await fetchLedgerBench(
      "runs",
      { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) },
      15_000,
    );
    const data: unknown = await response.json().catch(() => null);
    if (response.status === 202) {
      return Response.json({ run_id: runIdFromResponse(data) }, { status: 202 });
    }
    const errors = backendErrors(data);
    if ((response.status >= 400 && response.status < 500) || (response.status === 503 && errors.length)) {
      return rejected(errors.length ? errors : ["The API rejected the benchmark configuration."], response.status);
    }
  } catch {
    // A transport failure or unreadable acknowledgement can occur after persistence.
  }
  return rejected(["Submission could not be confirmed. The API may have saved the run."], 502, true);
}
