import type { NextConfig } from "next";

const config: NextConfig = process.env.NODE_ENV === "development" && process.env.LEDGERBENCH_E2E_PUBLISHED_RESULTS_PATH
  ? { distDir: ".next/e2e" }
  : {};

export default config;
