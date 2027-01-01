import "server-only";

import { open } from "node:fs/promises";
import { isAbsolute } from "node:path";
import { readPublishedBoards } from "./published-results";

const maxBytes = 256 * 1024;

export async function loadPublishedBoards() {
  const fixturePath = process.env.NODE_ENV === "development" ? process.env.LEDGERBENCH_E2E_PUBLISHED_RESULTS_PATH : undefined;
  const path = fixturePath || process.env.LEDGERBENCH_PUBLISHED_RESULTS_PATH;
  if (!path) return { boards: [], fixture: false } as const;

  try {
    if (!isAbsolute(path)) throw new TypeError("Expected an absolute results path");
    const file = await open(path, "r");
    try {
      const stat = await file.stat();
      if (!stat.isFile() || stat.size > maxBytes) throw new TypeError("Invalid results file");
      const buffer = Buffer.alloc(maxBytes + 1);
      const { bytesRead } = await file.read(buffer, 0, buffer.length, 0);
      if (bytesRead > maxBytes || bytesRead !== stat.size) throw new TypeError("Invalid results size");
      const json: unknown = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(buffer.subarray(0, bytesRead)));
      return { boards: readPublishedBoards(json, fixturePath ? "fixture" : "published"), fixture: Boolean(fixturePath) } as const;
    } finally {
      await file.close();
    }
  } catch {
    return { error: true, fixture: Boolean(fixturePath) } as const;
  }
}
