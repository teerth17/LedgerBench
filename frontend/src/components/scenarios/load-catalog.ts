import "server-only";

import { parseCatalog } from "./catalog";

export async function loadCatalog() {
  try {
    const endpoint = new URL(process.env.LEDGERBENCH_API_URL ?? "http://127.0.0.1:8000/api/v1");
    if (
      (endpoint.protocol !== "http:" && endpoint.protocol !== "https:") ||
      endpoint.username || endpoint.password || endpoint.search || endpoint.hash
    ) {
      return null;
    }
    endpoint.pathname = `${endpoint.pathname.replace(/\/+$/, "")}/scenarios`;
    const response = await fetch(endpoint, {
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(5_000),
    });
    return response.ok ? parseCatalog(await response.json()) : null;
  } catch {
    return null;
  }
}
