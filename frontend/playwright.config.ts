import { resolve } from "node:path";
import { defineConfig, devices } from "@playwright/test";

const app = "http://127.0.0.1:3100";
const fixtures = "http://127.0.0.1:8187";

export default defineConfig({
  testDir: "./tests/e2e",
  workers: 1,
  forbidOnly: Boolean(process.env.CI),
  // Route transitions may wait for a cold Next.js development compile.
  expect: { timeout: 15_000 },
  reporter: "line",
  use: { baseURL: app, trace: "retain-on-failure" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      command: "node tests/e2e/fixture-api.mjs",
      url: `${fixtures}/ready`,
      reuseExistingServer: false,
    },
    {
      command: "npm run dev -- --hostname 127.0.0.1 --port 3100",
      url: `${app}/overview`,
      timeout: 120_000,
      reuseExistingServer: false,
      env: {
        LEDGERBENCH_API_URL: `${fixtures}/api/v1`,
        LEDGERBENCH_PUBLISHED_RESULTS_PATH: "",
        LEDGERBENCH_E2E_PUBLISHED_RESULTS_PATH: resolve(__dirname, "tests/fixtures/published-rankings.json"),
        NEXT_TELEMETRY_DISABLED: "1",
      },
    },
  ],
});
