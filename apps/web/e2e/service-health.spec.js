import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { test, expect } from "./fixtures.js";

// Plants a real open problem where the server keeps them (services/trainer/service_health.py), as
// a failed Anthropic call would -- the e2e server runs the deterministic stub gateway, which can't
// fail on its own. Its recovery probe has nothing to find wrong, so Retry clears it for real.
async function openAnthropicProblem(app) {
  const directory = path.join(app.runtime, "service_health");
  await mkdir(directory, { recursive: true });
  await writeFile(
    path.join(directory, "anthropic.json"),
    JSON.stringify({
      service: "anthropic",
      label: "Anthropic API",
      error: "Error code: 401 - invalid x-api-key",
      fix: "Check ANTHROPIC_API_KEY (and the account's credit) in the server's .env, then restart zettelkasten-trainer-api.",
      failing_since: "2026-11-20T18:34:43Z",
      last_failed_at: "2026-11-20T19:48:47Z",
    }),
  );
}

test("an open service problem blocks the whole app until a recheck succeeds", async ({ page, app }) => {
  await openAnthropicProblem(app);
  await page.goto(app.url);

  const screen = page.locator('[data-testid="service-problem-screen"]');
  await expect(screen).toBeVisible();
  await expect(page.locator('[data-testid="service-problem-label"]')).toHaveText("Anthropic API is failing");
  await expect(page.locator('[data-testid="service-problem-error"]')).toContainText("invalid x-api-key");
  await expect(page.locator('[data-testid="service-problem-fix"]')).toContainText("ANTHROPIC_API_KEY");
  // Everything else is gone, not just covered: no decks, review, or header actions.
  await expect(page.locator('[data-testid="deck-create-button"]')).toHaveCount(0);
  await expect(page.locator('[data-testid="open-all-concepts-button"]')).toHaveCount(0);

  await page.locator('[data-testid="service-problem-retry-button"]').click();
  await expect(screen).toHaveCount(0);
  await expect(page.locator('[data-testid="deck-create-button"]')).toBeVisible();
});

test("a problem opened while the app is in use blocks it on the next health poll", async ({ page, app }) => {
  await page.goto(app.url);
  await expect(page.locator('[data-testid="deck-create-button"]')).toBeVisible();
  await openAnthropicProblem(app);
  await expect(page.locator('[data-testid="service-problem-screen"]')).toBeVisible({ timeout: 20_000 });
});

test("losing the connection to the server is offline mode, not a service problem", async ({ page, app }) => {
  await openAnthropicProblem(app);
  await page.goto(app.url);
  await expect(page.locator('[data-testid="service-problem-screen"]')).toBeVisible();
  await page.evaluate(() => window.dispatchEvent(new Event("offline")));
  await expect(page.locator('[data-testid="status-line"]')).toHaveText("Offline");
  await expect(page.locator('[data-testid="service-problem-screen"]')).toHaveCount(0);
  await expect(page.locator('[data-testid="deck-create-button"]')).toBeVisible();
});
