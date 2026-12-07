import { test, expect, createDeck, createConcept, prepareReview, rate, ensureTab, startReview, finishSession } from "./fixtures.js";

test("a deck's Review button opens review for that deck, and Back returns home", async ({ page, app }) => {
  await createDeck(page, "Deck A");
  await createConcept(page, "Concept A");
  await createDeck(page, "Deck B");
  await createConcept(page, "Concept B");
  await app.worker();
  // Home shows only Decks and Concepts; Deck B is selected (last created), but pressing Deck A's
  // own Review button reviews Deck A.
  await expect(page.locator('[data-testid="review-view"]')).toHaveCount(0);
  await startReview(page, "Deck A");
  await expect(page.locator('[data-testid="review-deck-title"]')).toHaveText("Review: Deck A");
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Concept A");
  await expect(page.locator('[data-testid="deck-list"]')).toHaveCount(0);

  // Back leaves the session alone: Review again resumes the same one.
  await page.locator('[data-testid="review-back-button"]').click();
  await expect(page.locator('[data-testid="deck-list"]')).toBeVisible();
  await startReview(page, "Deck A");
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Concept A");
  expect(await app.query("SELECT status FROM review_sessions")).toEqual([{ status: "active" }]);
});

test("starting with nothing due finishes at once; Start again picks up questions generated later", async ({ page, app }) => {
  await createDeck(page);
  await createConcept(page, "Late question");
  await startReview(page);
  await expect(page.locator('[data-testid="question-box"]')).toHaveText("Session finished -- nothing left to review in this deck right now.");
  await expect(page.locator('[data-testid="next-question-button"]')).toBeDisabled();
  await app.worker();
  await startReview(page);
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Late question");
  expect(await app.query("SELECT status FROM review_sessions ORDER BY created_at")).toEqual([
    { status: "completed" },
    { status: "active" },
  ]);
});

test("fresh concepts remain available while previously reviewed concepts wait for their due date", async ({ page, app }) => {
  await prepareReview(page, app, 1);
  await rate(page, "Good");
  await expect(page.locator('[data-testid="queue-status"]')).toContainText("completed");
  await createConcept(page, "New concept");
  await app.worker();
  await startReview(page);
  await expect(page.locator('[data-testid="question-box"]')).toContainText("New concept");
  await expect(page.locator('[data-testid="queue-status"]')).toContainText("ordinary 0");
});

test("repeated Again keeps the same question and records every failed review", async ({ page, app }) => {
  await prepareReview(page, app, 1);
  const first = (await app.query("SELECT question_id FROM review_presentations"))[0].question_id;
  for (let i = 1; i <= 3; i++) {
    await rate(page, "Again");
    await expect(page.locator('[data-testid="question-box"]')).toContainText(`retry question ${first}`);
    expect(await app.query("SELECT * FROM schedule_decisions")).toHaveLength(i);
  }
  await rate(page, "Easy");
  await expect(page.locator('[data-testid="queue-status"]')).toContainText("completed");
  const rows = await app.query("SELECT next_state_json FROM schedule_decisions ORDER BY decided_at DESC");
  const memory = JSON.parse(rows[0].next_state_json);
  expect(memory.reps).toBe(4);
  expect(memory.lapses).toBe(3);
});

test("closed sessions do not allow Next to create new presentations", async ({ page, app }) => {
  await prepareReview(page, app, 2);
  await finishSession(page);
  const before = await app.query("SELECT * FROM review_presentations");
  const sessionId = (await app.query("SELECT session_id FROM review_sessions"))[0].session_id;
  const response = await page.request.post(`${app.url}/api/sessions/${sessionId}/next`, { data: { idempotency_key: "closed-next" } });
  expect(response.ok()).toBeTruthy();
  expect(await app.query("SELECT * FROM review_presentations")).toEqual(before);
});

test("switching decks and resuming retains each deck's separate live session", async ({ page, app }) => {
  await prepareReview(page, app, 1);
  await page.locator('[data-testid="show-answer-button"]').click();
  await expect(page.locator('[data-testid="reference-answer"]')).toBeVisible();
  await createDeck(page, "Other Deck");
  await createConcept(page, "Other concept");
  await app.worker();
  await startReview(page, "Other Deck");
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Other concept");
  await startReview(page, "Test Deck");
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Concept 1");
  await expect(page.locator('[data-testid="reference-answer"]')).toBeVisible();
  expect(await app.query("SELECT * FROM review_sessions")).toHaveLength(2);
});

test("empty tutor messages cannot create transcript rows", async ({ page, app }) => {
  await prepareReview(page, app, 1);
  await page.locator('[data-testid="tutor-message-input"]').fill("   ");
  await page.locator('[data-testid="tutor-send-button"]').click();
  expect(await app.query("SELECT * FROM tutor_messages")).toHaveLength(0);
  await expect(page.getByRole("alert")).toBeHidden();
});

test("deck rows show what's due in red, and Nothing due once it's reviewed", async ({ page, app }) => {
  await prepareReview(page, app, 1);
  await ensureTab(page, "Decks");
  const due = page.locator('[data-testid="deck-due-count"]');
  await expect(due).toHaveText("1 due");
  const [red, green] = await due.evaluate((node) => getComputedStyle(node).color.match(/\d+/g).map(Number));
  expect(red).toBeGreaterThan(150);
  expect(green).toBeLessThan(100);

  await startReview(page);
  await rate(page, "Good");
  await ensureTab(page, "Decks");
  await expect(due).toHaveText("Nothing due");
});
