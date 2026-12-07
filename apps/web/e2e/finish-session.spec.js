import { rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { test, expect, prepareReview, finishSession } from "./fixtures.js";

async function discussCurrentCard(page) {
  await page.locator('[data-testid="tutor-message-input"]').fill("A good answer");
  await page.locator('[data-testid="tutor-send-button"]').click();
  await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("Stub tutor:");
}

test("Finish Session returns home at once; the discussed card is graded and leaves the due count, the untouched one stays due", async ({ page, app }) => {
  const hold = path.join(app.runtime, "hold-evaluator");
  await prepareReview(page, app, 2);
  await discussCurrentCard(page);
  await writeFile(hold, "");
  await finishSession(page);
  await expect(page.locator('[data-testid="home-notice"]')).toContainText("Grading 1 concept from your chat");
  await expect(page.locator('[data-testid="deck-due-count"]')).toHaveText("1 due");
  await rm(hold);
  await expect(page.locator('[data-testid="home-notice"]')).toHaveText("Session finished. Graded 1 concept from your chat.");
  await expect.poll(async () => (await app.query("SELECT * FROM assessments")).length).toBe(1);
  await page.locator('[data-testid="refresh-button"]').click();
  await expect(page.locator('[data-testid="deck-due-count"]')).toHaveText("1 due");
});

test("after grading, the notice says how many concepts were graded and how many were too thin to grade", async ({ page, app }) => {
  await writeFile(path.join(app.runtime, "ungraded-evaluator"), "");
  await prepareReview(page, app, 3);
  await discussCurrentCard(page);
  await page.locator('[data-testid="next-question-button"]').click();
  await expect(page.locator('[data-testid="tutor-transcript"]')).not.toContainText("Stub tutor:"); // on the next card
  await discussCurrentCard(page);
  const hold = path.join(app.runtime, "hold-evaluator");
  await writeFile(hold, "");
  await finishSession(page);
  await expect(page.locator('[data-testid="home-notice"]')).toContainText("Grading 2 concepts from your chat");
  await rm(hold);
  await expect(page.locator('[data-testid="home-notice"]')).toHaveText(
    "Session finished. 2 concepts couldn't be graded (answer too short) and are due again.",
  );
  await expect(page.locator('[data-testid="deck-due-count"]')).toHaveText("3 due");
});

test("a chat that can't be graded blocks the app until Retry grades it", async ({ page, app }) => {
  const flag = path.join(app.runtime, "fail-evaluator");
  await writeFile(flag, "");
  await prepareReview(page, app, 2);
  await discussCurrentCard(page);
  await finishSession(page);

  // The health poll (every 15s) picks up the failure.
  const screen = page.locator('[data-testid="service-problem-screen"]');
  await expect(screen).toBeVisible({ timeout: 20000 });
  await expect(page.locator('[data-testid="service-problem-label"]')).toHaveText("Grading a finished session is failing");
  await expect(page.locator('[data-testid="service-problem-error"]')).toContainText("Concept 1");
  expect(await app.query("SELECT * FROM assessments")).toHaveLength(0);

  await rm(flag);
  await page.locator('[data-testid="service-problem-retry-button"]').click();
  await expect(screen).toHaveCount(0);
  expect(await app.query("SELECT * FROM assessments")).toHaveLength(1);
  await expect(page.locator('[data-testid="deck-due-count"]')).toHaveText("1 due");
});
