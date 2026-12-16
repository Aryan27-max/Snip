// Playwright tests of Snip's main flows (PRD v1.1 "Quality": Playwright for the main flows), run against the
// docker compose stack:
//   docker compose up --build -d
//   cd e2e && npm install && npx playwright install chromium && npx playwright test
// Other ports (e.g. SNIP_WEB_PORT=3001 when the stack runs there): SNIP_WEB, SNIP_API and SNIP_MAIL below.
import { defineConfig, devices } from "@playwright/test";

export const WEB = process.env.SNIP_WEB ?? "http://localhost:3000";
export const API = process.env.SNIP_API ?? "http://localhost:8000"; // short links live here
export const MAIL = process.env.SNIP_MAIL ?? "http://localhost:8025"; // Mailpit: every email Snip sends

export default defineConfig({
  testDir: "./tests",
  timeout: 60_000,
  expect: { timeout: 10_000 },
  fullyParallel: false, // the flows build on each other: one company, signed up once
  workers: 1,
  reporter: [["list"], ["html", { open: "never" }]],
  use: { baseURL: WEB, trace: "retain-on-failure", screenshot: "only-on-failure" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
