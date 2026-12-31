import "server-only";

import { fetchLedgerBench } from "../../lib/ledgerbench-api";
import { parseCatalog } from "./catalog";

export async function loadCatalog() {
  try {
    const response = await fetchLedgerBench("scenarios");
    return response.ok ? parseCatalog(await response.json()) : null;
  } catch {
    return null;
  }
}
