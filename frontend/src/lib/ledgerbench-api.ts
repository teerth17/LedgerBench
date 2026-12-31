import "server-only";

export async function fetchLedgerBench(
  path: string,
  { query, ...options }: RequestInit & { query?: URLSearchParams } = {},
  timeout = 5_000,
) {
  const endpoint = new URL(process.env.LEDGERBENCH_API_URL ?? "http://127.0.0.1:8000/api/v1");
  if (
    (endpoint.protocol !== "http:" && endpoint.protocol !== "https:") ||
    endpoint.username || endpoint.password || endpoint.search || endpoint.hash
  ) {
    throw new TypeError("Invalid LedgerBench API URL");
  }
  endpoint.pathname = `${endpoint.pathname.replace(/\/+$/, "")}/${path}`;
  if (query) endpoint.search = query.toString();
  const deadline = AbortSignal.timeout(timeout);
  return fetch(endpoint, {
    ...options,
    cache: "no-store",
    redirect: "error",
    signal: options.signal ? AbortSignal.any([options.signal, deadline]) : deadline,
  });
}
