import { test, expect, createDeck, createConcept, prepareReview, rate, noteFile, selectDeck } from "./fixtures.js";

test("a lost concept-save response can be retried without creating a duplicate", async ({ page, app }) => {
  await createDeck(page);
  let first = true;
  await page.route("**/api/concepts", async (route) => {
    if (route.request().method() === "POST" && first) {
      first = false;
      await route.fetch();
      await route.abort("failed");
    } else await route.continue();
  });
  await page.locator('[data-testid="concept-title-input"]').fill("Retry me");
  await page.locator('[data-testid="concept-markdown-input"]').fill("Retain this draft");
  await page.locator('[data-testid="concept-save-button"]').click();
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(page.locator('[data-testid="concept-markdown-input"]')).toHaveValue("Retain this draft");
  await page.getByRole("button", { name: "Dismiss" }).click();
  await page.locator('[data-testid="concept-save-button"]').click();
  await expect(page.locator('[data-testid="concept-item"]')).toHaveCount(1);
  expect(await app.query("SELECT * FROM concepts")).toHaveLength(1);
});

test("failed import response preserves its idempotency key for a safe retry", async ({ page, app }) => {
  await createDeck(page);
  let first = true;
  await page.route("**/api/concepts", async (route) => {
    if (route.request().method() === "POST" && first) {
      first = false;
      await route.fetch();
      await route.abort("failed");
    } else await route.continue();
  });
  const file = noteFile("retry.txt", "#+title: Retry import\nBody");
  await page.locator('[data-testid="concept-file-input"]').setInputFiles(file);
  await expect(page.locator('[data-testid="concept-import-status"]')).toContainText("0 of 1");
  await expect(page.getByRole("alert")).toContainText("retry.txt");
  await page.getByRole("button", { name: "Dismiss" }).click();
  await page.locator('[data-testid="concept-file-input"]').setInputFiles(file);
  await expect(page.locator('[data-testid="concept-import-status"]')).toContainText("1 of 1");
  expect(await app.query("SELECT * FROM concepts")).toHaveLength(1);
});

test("manual save stays disabled during import and deck switching cannot redirect the batch", async ({ page, app }) => {
  await createDeck(page, "Deck A");
  await createDeck(page, "Deck B");
  await selectDeck(page, "Deck A");
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  let reached;
  const started = new Promise((resolve) => { reached = resolve; });
  await page.route("**/api/concepts", async (route) => {
    reached();
    await gate;
    await route.continue();
  });
  await page.locator('[data-testid="concept-file-input"]').setInputFiles([noteFile("a.md", "A"), noteFile("b.md", "B")]);
  await started;
  await expect(page.locator('[data-testid="concept-save-button"]')).toBeDisabled();
  await expect(page.locator('[data-testid="concept-file-button"]')).toBeDisabled();
  await selectDeck(page, "Deck B");
  release();
  await expect(page.locator('[data-testid="concept-import-status"]')).toContainText("2 of 2");
  await expect(page.locator('[data-testid="concept-item"]')).toHaveCount(0);
  expect(await app.query("SELECT decks.title FROM concepts JOIN decks USING (deck_id)")).toEqual([{ title: "Deck A" }, { title: "Deck A" }]);
});

test("double-clicking a rating cannot grade the next unseen card", async ({ page, app }) => {
  await prepareReview(page, app, 3);
  await page.locator('[data-testid="show-answer-button"]').click();
  await page.locator('[data-testid="rating-button-good"]').dblclick();
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Concept 2");
  expect(await app.query("SELECT * FROM schedule_decisions")).toHaveLength(1);
  await expect(page.getByRole("alert")).toBeHidden();
});

test("failed tutor requests retain the typed message for retry", async ({ page, app }) => {
  await prepareReview(page, app, 1);
  await page.route("**/tutor-stream", (route) => route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ error: "Tutor temporarily unavailable" }) }));
  await page.locator('[data-testid="tutor-message-input"]').fill("Please explain this again");
  await page.locator('[data-testid="tutor-send-button"]').click();
  await expect(page.getByRole("alert")).toContainText("Tutor temporarily unavailable");
  await expect(page.locator('[data-testid="tutor-message-input"]')).toHaveValue("Please explain this again");
});

test("a failed deck selection is shown as an error rather than an unhandled rejection", async ({ page }) => {
  await createDeck(page, "Deck A");
  await createDeck(page, "Deck B");
  await page.route("**/api/decks/*", (route) => route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ error: "Deck temporarily unavailable" }) }));
  await selectDeck(page, "Deck A");
  await expect(page.getByRole("alert")).toContainText("Deck temporarily unavailable");
});

for (const width of [375, 768, 1440]) {
  test(`layout stays within a ${width}px viewport during review`, async ({ page, app }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    await prepareReview(page, app, 1);
    await page.locator('[data-testid="show-answer-button"]').click();
    await expect(page.locator('[data-testid="reference-answer"]')).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.screenshot({ path: testInfo.outputPath(`review-${width}.png`), fullPage: true });
  });
}
