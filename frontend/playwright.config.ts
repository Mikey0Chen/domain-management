import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./tests",
  fullyParallel: false,
  workers: 1,
  maxFailures: 1,
  // The verification host is a small box with swap pressure: allow a page and its assertions
  // more time than the 30-second default so runs reflect the product, not the host.
  timeout: 90_000,
  expect: { timeout: 15_000 },
  use: {
    baseURL: process.env.PLAYWRIGHT_BASE_URL ?? "https://127.0.0.1:8088",
    ignoreHTTPSErrors: process.env.E2E_ALLOW_SELF_SIGNED === "true",
    trace: "off",
    // The verification host is a small single box: keep one renderer process and a bounded JS
    // heap so Chromium is not OOM-killed mid-run. The checks are page-level and need no more.
    launchOptions: {
      args: [
        "--disable-gpu",
        "--renderer-process-limit=1",
        "--js-flags=--max-old-space-size=256",
      ],
    },
  },
  reporter: "list",
});
