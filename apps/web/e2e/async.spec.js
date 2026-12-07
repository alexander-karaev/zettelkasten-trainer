import { test, expect, createDeck, createConcept, prepareReview, startReview, selectDeck } from "./fixtures.js";

test("late deck response cannot overwrite the currently selected deck", async ({ page }) => {
  await createDeck(page, "Deck A");
  await createConcept(page, "Only A");
  await createDeck(page, "Deck B");
  await createConcept(page, "Only B");
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  let reached;
  const started = new Promise((resolve) => { reached = resolve; });
  let first = true;
  await page.route("**/api/decks/*", async (route) => {
    if (first) {
      first = false;
      const response = await route.fetch();
      reached();
      await gate;
      await route.fulfill({ response });
    } else await route.continue();
  });
  await selectDeck(page, "Deck A");
  await started;
  await selectDeck(page, "Deck B");
  await expect(page.locator('[data-testid="deck-list-item"]').filter({ hasText: "Deck B" })).toHaveAttribute("data-selected", "true");
  const late = page.waitForResponse((response) => response.url().includes("/api/decks/") && response.request().method() === "GET");
  release();
  await late;
  await expect(page.locator('[data-testid="concept-item-title"]')).toHaveText(["Only B"]);
  await expect(page.locator('[data-testid="deck-list-item"]').filter({ hasText: "Deck B" })).toHaveAttribute("data-selected", "true");
});

// The old app had two separate forms (a "discuss answer" field and a "tutor chat" field) that
// both posted to the same /tutor-stream endpoint. The rewrite unifies them into one chat surface,
// so this covers what used to be two parameterized cases (one per form) as a single test.
test("a streaming error is surfaced and preserves the draft", async ({ page, app }) => {
  await prepareReview(page, app, 1);
  await page.route("**/tutor-stream", (route) => route.fulfill({
    status: 200, contentType: "text/event-stream",
    body: 'event: error\ndata: {"type":"error","error":"Model failed during streaming"}\n\n',
  }));
  await page.locator('[data-testid="tutor-message-input"]').fill("Keep my draft");
  await page.locator('[data-testid="tutor-send-button"]').click();
  await expect(page.getByRole("alert")).toContainText("Model failed during streaming");
  await expect(page.locator('[data-testid="tutor-message-input"]')).toHaveValue("Keep my draft");
});

test("a hard network failure while chatting also retains the draft", async ({ page, app }) => {
  await prepareReview(page, app, 1);
  await page.route("**/tutor-stream", (route) => route.abort("failed"));
  await page.locator('[data-testid="tutor-message-input"]').fill("My long answer");
  await page.locator('[data-testid="tutor-send-button"]').click();
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(page.locator('[data-testid="tutor-message-input"]')).toHaveValue("My long answer");
});

test("failed tutor request can be retried without duplicate visible messages", async ({ page, app }) => {
  await prepareReview(page, app, 1);
  await page.route("**/tutor-stream", (route) => route.fulfill({ status: 503, contentType: "application/json", body: '{"error":"Try again"}' }), { times: 1 });
  await page.locator('[data-testid="tutor-message-input"]').fill("A single question");
  await page.locator('[data-testid="tutor-send-button"]').click();
  await expect(page.getByRole("alert")).toContainText("Try again");
  await page.getByRole("button", { name: "Dismiss" }).click();
  await page.locator('[data-testid="tutor-send-button"]').click();
  await expect(page.locator('[data-testid="chat-message-body"]')).toHaveCount(2);
  await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("Stub tutor:");
  expect(await app.query("SELECT * FROM tutor_messages")).toHaveLength(2);
});

test("switching decks during a delayed Start cannot display the previous deck's session", async ({ page, app }) => {
  await createDeck(page, "Deck A");
  await createConcept(page, "Only A");
  await createDeck(page, "Deck B");
  await createConcept(page, "Only B");
  await app.worker();
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  let reached;
  const started = new Promise((resolve) => { reached = resolve; });
  await page.route("**/api/decks/*/sessions", async (route) => {
    const response = await route.fetch();
    reached();
    await gate;
    await route.fulfill({ response });
  });
  await startReview(page, "Deck A");
  await started;
  // Back, then Deck B's Review, while Deck A's start is still in flight.
  await startReview(page, "Deck B");
  await expect(page.locator('[data-testid="review-deck-title"]')).toHaveText("Review: Deck B");
  const response = page.waitForResponse((r) => r.url().endsWith("/sessions"));
  release();
  await response;
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Only B");
  await expect(page.locator('[data-testid="question-box"]')).not.toContainText("Only A");
});

test("a truncated tutor stream is an error and does not erase the draft", async ({ page, app }) => {
  await prepareReview(page, app, 1);
  await page.route("**/tutor-stream", (route) => route.fulfill({
    status: 200, contentType: "text/event-stream",
    body: 'event: text_delta\ndata: {"type":"text_delta","text":"An incomplete answer"}\n\n',
  }));
  await page.locator('[data-testid="tutor-message-input"]').fill("Keep this question");
  await page.locator('[data-testid="tutor-send-button"]').click();
  await expect(page.getByRole("alert")).toContainText("ended before the response completed");
  await expect(page.locator('[data-testid="tutor-message-input"]')).toHaveValue("Keep this question");
});

for (const action of ["show-answer", "ratings", "next", "finish", "focus"]) {
  test(`delayed ${action} response cannot restore a session after switching decks`, async ({ page, app }) => {
    await prepareReview(page, app, 2);
    if (action === "finish") {
      await page.locator('[data-testid="show-answer-button"]').click();
      await page.locator('[data-testid="rating-button-good"]').click();
      await expect(page.locator('[data-testid="feedback-box"]')).toContainText("manual rating saved");
    }
    if (action === "focus") {
      await page.locator('[data-testid="next-question-button"]').click();
      await expect(page.locator('[data-testid="question-box"]')).toContainText("Concept 2");
    }
    await createDeck(page, "Other deck");
    await startReview(page, "Test Deck");
    await expect(page.locator('[data-testid="queue-status"]')).toContainText("active");
    if (action === "ratings") {
      await page.locator('[data-testid="show-answer-button"]').click();
      await expect(page.locator('[data-testid="reference-answer"]')).toBeVisible();
    }
    let release;
    const gate = new Promise((resolve) => { release = resolve; });
    let reached;
    const started = new Promise((resolve) => { reached = resolve; });
    await page.route(`**/api/sessions/*/${action}`, async (route) => {
      const response = await route.fetch();
      reached();
      await gate;
      await route.fulfill({ response });
    });
    const selector = {
      "show-answer": '[data-testid="show-answer-button"]',
      ratings: '[data-testid="rating-button-good"]',
      next: '[data-testid="next-question-button"]',
      finish: '[data-testid="finish-session-button"]',
      focus: '[data-testid="presentation-item"]',
    }[action];
    await page.locator(selector).first().click();
    await started;
    // Other deck has nothing to review, so its own session finishes at once -- what must not
    // happen is the delayed Test Deck response bringing that deck's session back into view.
    await startReview(page, "Other deck");
    await expect(page.locator('[data-testid="review-deck-title"]')).toHaveText("Review: Other deck");
    const response = page.waitForResponse((r) => r.url().endsWith(`/${action}`));
    release();
    await response;
    await page.locator('[data-testid="refresh-button"]').click();
    await expect(page.locator('[data-testid="queue-status"]')).toHaveText("completed | ordinary 0 | retries 0");
    await expect(page.locator('[data-testid="question-box"]')).not.toContainText("Concept");
  });
}
