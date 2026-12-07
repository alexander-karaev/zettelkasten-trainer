import { test, expect, prepareReview, rate, createDeck, createConcept, imageFile, pdfFile, startReview, finishSession } from "./fixtures.js";

test("reveal does not advance or schedule; Good advances once and stores FSRS state", async ({ page, app }) => {
  await prepareReview(page, app);
  const first = await page.locator('[data-testid="question-box"]').textContent();
  await expect(page.locator('[data-testid="reference-answer"]')).toBeHidden();
  await page.locator('[data-testid="show-answer-button"]').click();
  await expect(page.locator('[data-testid="reference-answer"]')).toContainText("A correct answer");
  await expect(page.locator('[data-testid="question-box"]')).toHaveText(first);
  expect(await app.query("SELECT * FROM schedule_decisions")).toEqual([]);
  await page.locator('[data-testid="rating-button-good"]').click();
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Concept 2");
  const rows = await app.query("SELECT * FROM schedule_decisions");
  expect(rows).toHaveLength(1);
  const memory = JSON.parse(rows[0].next_state_json);
  expect(memory.scheduler).toBe("py-fsrs");
  expect(memory.reps).toBe(1);
  expect(memory.lapses).toBe(0);
  expect(memory.stability).toBeGreaterThan(0);
  expect(memory.next_due_at).toBe(rows[0].next_due_at);
  await expect(page.locator('[data-testid="reference-answer"]')).toBeHidden();
});

for (const label of ["Hard", "Easy"]) {
  test(`${label} rating on the last card persists its grade and finishes the session`, async ({ page, app }) => {
    await prepareReview(page, app, 1);
    await rate(page, label);
    const rows = await app.query("SELECT scheduling_signal_json FROM assessments");
    expect(JSON.parse(rows[0].scheduling_signal_json).label).toBe(label);
    await expect(page.locator('[data-testid="queue-status"]')).toContainText("completed");
    await expect(page.locator('[data-testid="rating-buttons"]')).toBeHidden();
    await app.worker();
    const generated = await app.query("SELECT * FROM prepared_questions");
    expect(generated.length).toBe(2);
    await app.worker();
    expect(await app.query("SELECT * FROM prepared_questions")).toHaveLength(2);
  });
}

test("Again returns the same question after two others, then Good resolves the retry", async ({ page, app }) => {
  await prepareReview(page, app);
  const first = (await app.query("SELECT question_id FROM review_presentations ORDER BY shown_at"))[0].question_id;
  await rate(page, "Again");
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Concept 2");
  await rate(page, "Good");
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Concept 3");
  await rate(page, "Good");
  await expect(page.locator('[data-testid="question-box"]')).toContainText(`retry question ${first}`);
  await rate(page, "Good");
  await expect(page.locator('[data-testid="queue-status"]')).toContainText("completed");
  const decisions = await app.query("SELECT next_state_json FROM schedule_decisions ORDER BY decided_at");
  expect(decisions).toHaveLength(4);
  const memory = JSON.parse(decisions[3].next_state_json);
  expect(memory.reps).toBe(2);
  expect(memory.lapses).toBe(1);
});

test("finishing preserves Again for immediate retry in the next session", async ({ page, app }) => {
  await prepareReview(page, app, 2);
  await rate(page, "Again");
  await finishSession(page);
  await startReview(page);
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Concept 1");
  await expect(page.locator('[data-testid="question-box"]')).toContainText("retry question");
  expect(await app.query("SELECT * FROM schedule_decisions")).toHaveLength(1);
});

test("finishing with unreviewed questions left in the queue leaves them untouched for next time", async ({ page, app }) => {
  await prepareReview(page, app, 2);
  await finishSession(page);
  expect(await app.query("SELECT * FROM review_attempts")).toHaveLength(0);
  await startReview(page);
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Concept 1");
});

test("refresh and Start resume a live session without duplicating presentations", async ({ page, app }) => {
  await prepareReview(page, app, 2);
  await page.locator('[data-testid="show-answer-button"]').click();
  await expect(page.locator('[data-testid="reference-answer"]')).toBeVisible();
  const before = await app.query("SELECT * FROM review_presentations");
  await page.reload();
  await expect(page.locator('[data-testid="status-line"]')).toContainText("Backend ready");
  await startReview(page);
  await expect(page.locator('[data-testid="reference-answer"]')).toBeVisible();
  expect(await app.query("SELECT * FROM review_sessions")).toHaveLength(1);
  expect(await app.query("SELECT * FROM review_presentations")).toHaveLength(before.length);
});

test("LaTeX renders in questions, revealed answers and chat with local assets", async ({ page, app }) => {
  const violations = [];
  page.on("console", (message) => {
    if (message.type() === "error" && /Content Security Policy|Refused to/.test(message.text())) violations.push(message.text());
  });
  await createDeck(page, "Math");
  await createConcept(page, "$x^2$", "Recall $\\frac{1}{2}$ and $$y=x^2$$.");
  await app.worker();
  await startReview(page);
  await expect(page.locator('[data-testid="question-box"] .katex').first()).toBeVisible();
  await page.locator('[data-testid="show-answer-button"]').click();
  await expect(page.locator('[data-testid="reference-answer"] .katex').first()).toBeVisible();
  await page.locator('[data-testid="tutor-message-input"]').fill("Explain $x^2$");
  await page.locator('[data-testid="tutor-send-button"]').click();
  await expect(page.locator('[data-testid="tutor-transcript"] .katex').first()).toBeVisible();
  await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("Stub tutor:");
  expect(violations).toEqual([]);
});

test("tutor conversation persists, focus can change, and finishing creates an assessment", async ({ page, app }) => {
  await prepareReview(page, app, 2);
  await page.locator('[data-testid="tutor-message-input"]').fill("My good answer");
  await page.locator('[data-testid="tutor-send-button"]').click();
  await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("Stub tutor:");
  await expect(page.locator('[data-testid="feedback-box"]')).toHaveText("Tutor response saved.");
  expect(await app.query("SELECT * FROM schedule_decisions")).toHaveLength(0);
  await page.locator('[data-testid="next-question-button"]').click();
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Concept 2");
  await page.locator('[data-testid="presentation-item"]').first().click();
  await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("My good answer");
  await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("Stub tutor:");
  await finishSession(page);
  await expect.poll(async () => (await app.query("SELECT * FROM schedule_decisions")).length).toBe(1);
});

test("a manual rating given mid-chat is recorded as manual, not through the evaluator, and preserves the chat", async ({
  page,
  app,
}) => {
  await prepareReview(page, app, 2);
  await page.locator('[data-testid="tutor-message-input"]').fill("Let me think about this one");
  await page.locator('[data-testid="tutor-send-button"]').click();
  await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("Stub tutor:");

  await page.locator('[data-testid="show-answer-button"]').click();
  await expect(page.locator('[data-testid="reference-answer"]')).toBeVisible();
  await page.locator('[data-testid="rating-button-good"]').click();
  await expect(page.locator('[data-testid="feedback-box"]')).toHaveText("Good: manual rating saved.");

  const assessments = await app.query("SELECT provenance_json, scheduling_signal_json FROM assessments");
  expect(assessments).toHaveLength(1);
  expect(JSON.parse(assessments[0].provenance_json).provider).toBe("manual");
  expect(JSON.parse(assessments[0].scheduling_signal_json).label).toBe("Good");

  // The chat itself is never discarded by a manual rating -- only its evaluation is skipped.
  const messages = await app.query(
    "SELECT content FROM tutor_messages WHERE content = 'Let me think about this one'",
  );
  expect(messages).toHaveLength(1);

  await expect(page.locator('[data-testid="question-box"]')).toContainText("Concept 2");
});

test("Finish Concept grades a chat discussion immediately without closing the session", async ({ page, app }) => {
  await prepareReview(page, app, 2);
  await expect(page.locator('[data-testid="finish-concept-button"]')).toBeDisabled();
  await page.locator('[data-testid="tutor-message-input"]').fill("A good answer");
  await page.locator('[data-testid="tutor-send-button"]').click();
  await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("Stub tutor:");
  await expect(page.locator('[data-testid="finish-concept-button"]')).toBeEnabled();

  await page.locator('[data-testid="finish-concept-button"]').click();
  await expect(page.locator('[data-testid="feedback-box"]')).toContainText("graded from chat");
  expect(await app.query("SELECT * FROM assessments")).toHaveLength(1);
  // The session itself is still active -- Finish Concept only resolves the one concept.
  await expect(page.locator('[data-testid="queue-status"]')).toContainText("active");
  await expect(page.locator('[data-testid="finish-concept-button"]')).toBeDisabled();
});

test("tutor chat accepts an attached image instead of a typed answer and renders it in the transcript", async ({ page, app }) => {
  await prepareReview(page, app, 1);
  // The Photo button: images only, so phones open the photo picker (Google Photos on Android).
  const photoInput = page.locator('[data-testid="tutor-photo-input"]');
  await expect(photoInput).toHaveAttribute("accept", "image/*");
  await photoInput.setInputFiles(imageFile());
  await expect(page.locator('[data-testid="tutor-pending-image"]')).toBeVisible();
  await page.locator('[data-testid="tutor-send-button"]').click();
  await expect(page.locator('[data-testid="chat-message-image"]')).toBeVisible();
  await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("I can see 1 attached file.");
  const attachmentRow = await app.query(
    `SELECT a.path, a.media_type FROM message_attachments a
     JOIN tutor_messages m ON m.message_id = a.message_id
     WHERE m.role = 'user'`,
  );
  expect(attachmentRow[0].media_type).toBe("image/png");
  expect(attachmentRow[0].path).toMatch(/^assets\/.+\.png$/);
  const assetResponse = await page.request.get(`${new URL(page.url()).origin}/api/${attachmentRow[0].path}`);
  expect(assetResponse.status()).toBe(200);
  expect(assetResponse.headers()["content-type"]).toBe("image/png");
});

test("tutor chat accepts an image and a PDF together in one message", async ({ page, app }) => {
  await prepareReview(page, app, 1);
  await page.locator('[data-testid="tutor-image-input"]').setInputFiles([imageFile(), pdfFile()]);
  await expect(page.locator('[data-testid="tutor-pending-image"]')).toBeVisible();
  await expect(page.locator('[data-testid="tutor-pending-pdf"]')).toBeVisible();
  await page.locator('[data-testid="tutor-send-button"]').click();
  await expect(page.locator('[data-testid="chat-message-image"]')).toBeVisible();
  await expect(page.locator('[data-testid="chat-message-pdf"]')).toBeVisible();
  await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("I can see 2 attached files.");
  const attachmentRows = await app.query(
    `SELECT a.media_type FROM message_attachments a
     JOIN tutor_messages m ON m.message_id = a.message_id
     WHERE m.role = 'user' ORDER BY a.position`,
  );
  expect(attachmentRows.map((row) => row.media_type)).toEqual(["image/png", "application/pdf"]);
});

test("Git projection rebuild preserves review memory and browser-visible concepts", async ({ page, app }) => {
  await prepareReview(page, app, 1);
  await rate(page, "Good");
  await expect(page.locator('[data-testid="queue-status"]')).toContainText("completed");
  await app.worker();
  const before = await app.query("SELECT * FROM schedule_decisions ORDER BY decision_id");
  await app.worker("--rebuild-projection");
  expect(await app.query("SELECT * FROM schedule_decisions ORDER BY decision_id")).toEqual(before);
  await page.reload();
  await expect(page.locator('[data-testid="concept-list"]')).toContainText("Concept 1");
  await startReview(page);
  await expect(page.locator('[data-testid="question-box"]')).toHaveText("Session finished -- nothing left to review in this deck right now.");
});
