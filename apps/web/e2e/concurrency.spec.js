import { test, expect, prepareReview, rate, startReview } from "./fixtures.js";

test("a stale second tab cannot rate the next card that it has never shown", async ({ page, context, app }) => {
  await prepareReview(page, app, 3);
  const second = await context.newPage();
  await second.goto(app.url);
  await expect(second.locator('[data-testid="status-line"]')).toContainText("Backend ready");
  await startReview(second);
  await expect(second.locator('[data-testid="question-box"]')).toContainText("Concept 1");
  await second.locator('[data-testid="show-answer-button"]').click();
  await expect(second.locator('[data-testid="reference-answer"]')).toBeVisible();
  await rate(page, "Good");
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Concept 2");
  const response = second.waitForResponse((r) => r.url().endsWith("/ratings"));
  await second.locator('[data-testid="rating-button-good"]').click();
  expect((await response).status()).toBe(400);
  expect(await app.query("SELECT * FROM schedule_decisions")).toHaveLength(1);
  await expect(second.getByRole("alert")).toContainText("focused question changed");
  await second.close();
});

test("a stale second tab cannot attach tutor messages to the next unseen card", async ({ page, context, app }) => {
  await prepareReview(page, app, 2);
  const second = await context.newPage();
  await second.goto(app.url);
  await expect(second.locator('[data-testid="status-line"]')).toContainText("Backend ready");
  await startReview(second);
  await expect(second.locator('[data-testid="question-box"]')).toContainText("Concept 1");
  await rate(page, "Good");
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Concept 2");
  await second.locator('[data-testid="tutor-message-input"]').fill("A question about Concept 1");
  const response = second.waitForResponse((r) => r.url().endsWith("/tutor-stream"));
  await second.locator('[data-testid="tutor-send-button"]').click();
  expect((await response).status()).toBe(400);
  expect(await app.query("SELECT * FROM tutor_messages")).toHaveLength(0);
  await expect(second.getByRole("alert")).toContainText("focused question changed");
  await expect(second.locator('[data-testid="tutor-message-input"]')).toHaveValue("A question about Concept 1");
  await second.close();
});
