import { defineConfig } from "@playwright/test";

// W52 T6: the post-deploy screen walk, run ON THE VPS by infra/scripts/live-check-vps.sh against
// the PUBLIC site (no web server here). Never part of the normal e2e suite: playwright.config.ts
// ignores e2e/live/**. Base URL, login and output folder come from the VPS env, never the repo.
export default defineConfig({
  testDir: ".",
  testMatch: "screen-walk.spec.ts",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: "line",
  timeout: 300_000,
  expect: { timeout: 30_000 },
  use: {
    baseURL: process.env.LIVE_SCREEN_BASE_URL,
    locale: "vi-VN",
    viewport: { width: 1280, height: 900 },
    headless: true,
  },
});
