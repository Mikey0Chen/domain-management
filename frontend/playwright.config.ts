import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./tests",
  fullyParallel: false,
  workers: 1,
  maxFailures: 1,
  use: {
    baseURL: process.env.PLAYWRIGHT_BASE_URL ?? "https://127.0.0.1:8088",
    ignoreHTTPSErrors: process.env.E2E_ALLOW_SELF_SIGNED === "true",
    trace: "off",
  },
  reporter: "list",
});
