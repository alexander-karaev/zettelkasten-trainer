import { defineConfig, devices } from "@playwright/test";

process.env.PLAYWRIGHT_BROWSERS_PATH ??= "0";

export default defineConfig({
  testDir: "./e2e",
  timeout: 45_000,
  expect: { timeout: 7_000 },
  fullyParallel: true,
  workers: 2,
  retries: 0,
  forbidOnly: Boolean(process.env.CI),
  reporter: [["list"], ["html", { open: "never" }]],
  use: { trace: "retain-on-failure", screenshot: "only-on-failure" },
  projects: [
    { name: "api", testMatch: "api.spec.js" },
    { name: "chromium", testIgnore: "api.spec.js", use: { ...devices["Desktop Chrome"] } },
    { name: "firefox", testIgnore: "api.spec.js", use: { ...devices["Desktop Firefox"] } },
    { name: "webkit", testIgnore: "api.spec.js", use: { ...devices["Desktop Safari"] } },
  ],
});
