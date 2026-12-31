import "server-only";

import { fetchLedgerBench } from "../../lib/ledgerbench-api";
import { parseExactSuiteJson, parseSuiteComparison } from "./contracts";

export async function loadSuiteComparison(id: string) {
  try {
    const [results, evidence] = await Promise.all([
      fetchLedgerBench(`suites/${id}/results`),
      fetchLedgerBench(`suites/${id}`),
    ]);
    if (results.status === 404 || evidence.status === 404) {
      return { error: "Benchmark suite not found." } as const;
    }
    if (!results.ok || !evidence.ok) return { error: "Suite results are unavailable." } as const;

    const [resultsBody, evidenceBody] = await Promise.all([results.text(), evidence.text()]);
    return {
      suite: parseSuiteComparison(parseExactSuiteJson(resultsBody), parseExactSuiteJson(evidenceBody), id),
    } as const;
  } catch {
    return { error: "Suite results are unavailable. Check the API and try again." } as const;
  }
}
