import { readFile } from "node:fs/promises";
import path from "node:path";
import { test, expect, ensureTab, createDeck, imageFile, pdfFile, prepareReview } from "./fixtures.js";

test("From Chat drafts and saves a concept from a conversation with an attached image", async ({ page, app }) => {
  await createDeck(page, "Papers");
  await ensureTab(page, "Concepts");

  await page.locator('[data-testid="concept-mode-chat-button"]').click();
  // No "New Chat" step -- sending the first message creates the chat implicitly.
  // The Photo button: images only, so phones open the photo picker (Google Photos on Android).
  const photoInput = page.locator('[data-testid="concept-chat-photo-input"]');
  await expect(photoInput).toHaveAttribute("accept", "image/*");
  await photoInput.setInputFiles(imageFile());
  await expect(page.locator('[data-testid="concept-chat-pending-image"]')).toBeVisible();
  await page.locator('[data-testid="concept-chat-message-input"]').fill("Here's a screenshot of the Bellman equation from my notes.");
  await page.locator('[data-testid="concept-chat-send-button"]').click();
  await expect(page.locator('[data-testid="concept-chat-message"]')).toHaveCount(2);
  await expect(page.locator('[data-testid="concept-chat-transcript"]')).toContainText("I can see 1 attached file.");
  await expect(page.locator('[data-testid="concept-chat-transcript"] img')).toBeVisible();

  await page.locator('[data-testid="concept-chat-draft-button"]').click();
  await expect(page.locator('[data-testid="concept-title-input"]')).not.toHaveValue("");
  await expect(page.locator('[data-testid="concept-pending-attachments"]')).toContainText("1 attachment");

  await page.locator('[data-testid="concept-save-button"]').click();
  await expect(page.locator('[data-testid="concept-item"]')).toHaveCount(1);

  const concepts = await app.query("SELECT concept_id, deck_id FROM concepts");
  expect(concepts).toHaveLength(1);
  const conceptPath = path.join(app.runtime, "learning_repo", "concepts", `${concepts[0].concept_id}.md`);
  const conceptFile = await readFile(conceptPath, "utf8");
  expect(conceptFile).toMatch(/attachments:\n  - path: assets\/.+\.png\n    media_type: image\/png/);
});

test("From Chat drafts and saves a concept from a conversation with an attached PDF and image together", async ({
  page,
  app,
}) => {
  await createDeck(page, "Papers");
  await ensureTab(page, "Concepts");

  await page.locator('[data-testid="concept-mode-chat-button"]').click();
  await page.locator('[data-testid="concept-chat-image-input"]').setInputFiles([pdfFile(), imageFile()]);
  await expect(page.locator('[data-testid="concept-chat-pending-pdf"]')).toBeVisible();
  await expect(page.locator('[data-testid="concept-chat-pending-image"]')).toBeVisible();
  await page.locator('[data-testid="concept-chat-message-input"]').fill("Here's the paper and a diagram from it.");
  await page.locator('[data-testid="concept-chat-send-button"]').click();
  await expect(page.locator('[data-testid="concept-chat-transcript"]')).toContainText("I can see 2 attached files.");
  await expect(page.locator('[data-testid="concept-chat-transcript"] [data-testid="concept-chat-message-pdf"]')).toBeVisible();

  await page.locator('[data-testid="concept-chat-draft-button"]').click();
  await expect(page.locator('[data-testid="concept-pending-attachments"]')).toContainText("2 attachments");

  await page.locator('[data-testid="concept-save-button"]').click();
  await expect(page.locator('[data-testid="concept-item"]')).toHaveCount(1);
  const concepts = await app.query("SELECT concept_id FROM concepts");
  expect(concepts).toHaveLength(1);
  const conceptPath = path.join(app.runtime, "learning_repo", "concepts", `${concepts[0].concept_id}.md`);
  const conceptFile = await readFile(conceptPath, "utf8");
  expect(conceptFile).toMatch(/media_type: application\/pdf/);
  expect(conceptFile).toMatch(/media_type: image\/png/);
});

test("a concept chat with no attachment drafts and saves a plain concept", async ({ page, app }) => {
  await createDeck(page, "Notes");
  await ensureTab(page, "Concepts");

  await page.locator('[data-testid="concept-mode-chat-button"]').click();
  await page.locator('[data-testid="concept-chat-message-input"]').fill("Policy gradients estimate the gradient of expected return.");
  await page.locator('[data-testid="concept-chat-send-button"]').click();
  await expect(page.locator('[data-testid="concept-chat-message"]')).toHaveCount(2);

  await page.locator('[data-testid="concept-chat-draft-button"]').click();
  await expect(page.locator('[data-testid="concept-title-input"]')).not.toHaveValue("");
  await expect(page.locator('[data-testid="concept-pending-attachments"]')).toBeHidden();

  await page.locator('[data-testid="concept-save-button"]').click();
  await expect(page.locator('[data-testid="concept-item"]')).toHaveCount(1);
  expect(await app.query("SELECT * FROM concepts")).toHaveLength(1);
});

test("switching Manual/Chat preserves the draft and the same chat, so the tutor can refine it", async ({ page, app }) => {
  await createDeck(page, "Refine");
  await ensureTab(page, "Concepts");

  await page.locator('[data-testid="concept-mode-chat-button"]').click();
  await page.locator('[data-testid="concept-chat-message-input"]').fill("Policy gradients estimate the gradient of expected return.");
  await page.locator('[data-testid="concept-chat-send-button"]').click();
  await expect(page.locator('[data-testid="concept-chat-message"]')).toHaveCount(2);

  await page.locator('[data-testid="concept-chat-draft-button"]').click();
  const draftedTitle = await page.locator('[data-testid="concept-title-input"]').inputValue();
  expect(draftedTitle).not.toBe("");

  // Switching back to Chat must show the SAME chat (not an empty state) -- the whole point is
  // being able to ask the tutor for a refinement without losing the thread.
  await page.locator('[data-testid="concept-mode-chat-button"]').click();
  await expect(page.locator('[data-testid="concept-chat-message"]')).toHaveCount(2);

  await page.locator('[data-testid="concept-chat-message-input"]').fill("Make the title shorter.");
  await page.locator('[data-testid="concept-chat-send-button"]').click();
  await expect(page.locator('[data-testid="concept-chat-message"]')).toHaveCount(4);

  // Switching to Manual and back must not have wiped the title the user already drafted.
  await page.locator('[data-testid="concept-mode-manual-button"]').click();
  await expect(page.locator('[data-testid="concept-title-input"]')).toHaveValue(draftedTitle);

  await page.locator('[data-testid="concept-mode-chat-button"]').click();
  await page.locator('[data-testid="concept-chat-draft-button"]').click();
  await page.locator('[data-testid="concept-save-button"]').click();
  await expect(page.locator('[data-testid="concept-item"]')).toHaveCount(1);
  expect(await app.query("SELECT * FROM concepts")).toHaveLength(1);
});

test("Discard requires confirmation, then archives the chat without leaving a usable draft behind", async ({ page, app }) => {
  await createDeck(page, "Discardable");
  await ensureTab(page, "Concepts");

  await page.locator('[data-testid="concept-mode-chat-button"]').click();
  await page.locator('[data-testid="concept-chat-message-input"]').fill("A throwaway idea.");
  await page.locator('[data-testid="concept-chat-send-button"]').click();
  await expect(page.locator('[data-testid="concept-chat-message"]')).toHaveCount(2);
  await page.locator('[data-testid="concept-chat-draft-button"]').click();
  await expect(page.locator('[data-testid="concept-title-input"]')).not.toHaveValue("");

  await page.locator('[data-testid="concept-discard-button"]').click();
  await expect(page.locator('[data-testid="concept-discard-confirm"]')).toBeVisible();
  // Cancel backs out without discarding anything.
  await page.locator('[data-testid="concept-discard-cancel-button"]').click();
  await expect(page.locator('[data-testid="concept-discard-confirm"]')).toBeHidden();
  await expect(page.locator('[data-testid="concept-title-input"]')).not.toHaveValue("");

  await page.locator('[data-testid="concept-discard-button"]').click();
  await page.locator('[data-testid="concept-discard-confirm-button"]').click();
  await expect(page.locator('[data-testid="concept-title-input"]')).toHaveValue("");
  await expect(page.locator('[data-testid="concept-markdown-input"]')).toHaveValue("");

  // The chat is archived, not deleted, and was never attached to any concept.
  const chats = await app.query("SELECT status, concept_id FROM concept_chats");
  expect(chats).toHaveLength(1);
  expect(chats[0].status).toBe("archived");
  expect(chats[0].concept_id).toBeNull();
  expect(await app.query("SELECT * FROM concepts")).toHaveLength(0);
});

test("a fresh chat after discarding never carries over the previous chat's messages", async ({ page, app }) => {
  await createDeck(page, "Isolation");
  await ensureTab(page, "Concepts");

  await page.locator('[data-testid="concept-mode-chat-button"]').click();
  await page.locator('[data-testid="concept-chat-message-input"]').fill("segue");
  await page.locator('[data-testid="concept-chat-send-button"]').click();
  await expect(page.locator('[data-testid="concept-chat-message"]')).toHaveCount(2);

  await page.locator('[data-testid="concept-discard-button"]').click();
  await page.locator('[data-testid="concept-discard-confirm-button"]').click();
  // Wait for the discard round trip (and the resulting chat=null re-render) before continuing --
  // otherwise the next send races the mutation and can still target the just-archived chat_id.
  await expect(page.locator('[data-testid="concept-discard-confirm"]')).toBeHidden();

  // Typing a new message with no chat active starts a genuinely new, empty chat.
  await page.locator('[data-testid="concept-chat-message-input"]').fill("advantage function in RL");
  await page.locator('[data-testid="concept-chat-send-button"]').click();
  await expect(page.locator('[data-testid="concept-chat-message"]')).toHaveCount(2);
  await expect(page.locator('[data-testid="concept-chat-transcript"]')).not.toContainText("segue");

  const chats = await app.query("SELECT chat_id, status FROM concept_chats ORDER BY created_at");
  expect(chats).toHaveLength(2);
  expect(chats[0].status).toBe("archived");
  expect(chats[1].status).toBe("active");
});

test("Edit Concept locks the whole app until it's saved or discarded", async ({ page, app }) => {
  await prepareReview(page, app, 1);
  await page.locator('[data-testid="tutor-message-input"]').fill("I think this definition is incomplete.");
  await page.locator('[data-testid="tutor-send-button"]').click();
  await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("Stub tutor:");

  const conceptsBefore = await app.query("SELECT concept_id, title, markdown FROM concepts");
  expect(conceptsBefore).toHaveLength(1);
  const originalConceptId = conceptsBefore[0].concept_id;

  await page.locator('[data-testid="edit-concept-button"]').click();

  // The lock screen replaces the whole app -- no tabs, no All Concepts/Refresh, nothing else
  // reachable -- without needing to navigate to a "Concepts" tab manually.
  await expect(page.locator('[data-testid="concept-edit-lock-screen"]')).toBeVisible();
  await expect(page.getByRole("tab", { name: "Review" })).toHaveCount(0);
  await expect(page.locator('[data-testid="open-all-concepts-button"]')).toHaveCount(0);

  // Edit opens straight into Chat mode, seeded with a copy of the review discussion.
  await expect(page.locator('[data-testid="concept-chat-message"]')).toHaveCount(2);
  await expect(page.locator('[data-testid="concept-chat-transcript"]')).toContainText(
    "I think this definition is incomplete.",
  );

  // Manual fields are prefilled with the EXISTING concept's content, not blank.
  await page.locator('[data-testid="concept-mode-manual-button"]').click();
  await expect(page.locator('[data-testid="concept-title-input"]')).toHaveValue(conceptsBefore[0].title);
  await expect(page.locator('[data-testid="concept-markdown-input"]')).toHaveValue(conceptsBefore[0].markdown);
  await expect(page.locator('[data-testid="concept-editing-indicator"]')).toBeVisible();

  // Continuing the edit chat must never leak back into the review session's own chat history.
  await page.locator('[data-testid="concept-mode-chat-button"]').click();
  await page.locator('[data-testid="concept-chat-message-input"]').fill("Please add an example.");
  await page.locator('[data-testid="concept-chat-send-button"]').click();
  await expect(page.locator('[data-testid="concept-chat-message"]')).toHaveCount(4);

  await page.locator('[data-testid="concept-mode-manual-button"]').click();
  await page.locator('[data-testid="concept-markdown-input"]').fill("A fully rewritten body.");
  await page.locator('[data-testid="concept-save-button"]').click();

  // Saving resolves the lock -- the app returns to normal.
  await expect(page.locator('[data-testid="concept-edit-lock-screen"]')).toHaveCount(0);

  const conceptsAfter = await app.query("SELECT concept_id, markdown FROM concepts");
  expect(conceptsAfter).toHaveLength(1);
  expect(conceptsAfter[0].concept_id).toBe(originalConceptId);
  expect(conceptsAfter[0].markdown).toBe("A fully rewritten body.");

  await ensureTab(page, "Review");
  await expect(page.locator('[data-testid="tutor-transcript"]')).not.toContainText("Please add an example.");
});

test("discarding an edit resolves the lock without changing the concept", async ({ page, app }) => {
  await prepareReview(page, app, 1);
  const conceptsBefore = await app.query("SELECT concept_id, markdown FROM concepts");

  await page.locator('[data-testid="edit-concept-button"]').click();
  await expect(page.locator('[data-testid="concept-edit-lock-screen"]')).toBeVisible();

  await page.locator('[data-testid="concept-mode-manual-button"]').click();
  await page.locator('[data-testid="concept-markdown-input"]').fill("A change that will be discarded.");
  await page.locator('[data-testid="concept-discard-button"]').click();
  await page.locator('[data-testid="concept-discard-confirm-button"]').click();

  await expect(page.locator('[data-testid="concept-edit-lock-screen"]')).toHaveCount(0);
  const conceptsAfter = await app.query("SELECT concept_id, markdown FROM concepts");
  expect(conceptsAfter).toEqual(conceptsBefore);
});

test("the edit lock survives a full page reload, not just staying within the same session", async ({ page, app }) => {
  await prepareReview(page, app, 1);
  await page.locator('[data-testid="edit-concept-button"]').click();
  await expect(page.locator('[data-testid="concept-edit-lock-screen"]')).toBeVisible();

  // Simulates quitting and reopening the app, not just a soft client-side navigation -- the lock
  // is read fresh from the server on every load, not from any local/session state.
  await page.reload();

  await expect(page.locator('[data-testid="concept-edit-lock-screen"]')).toBeVisible();
  await expect(page.getByRole("tab", { name: "Review" })).toHaveCount(0);
  await page.locator('[data-testid="concept-mode-manual-button"]').click();
  await expect(page.locator('[data-testid="concept-editing-indicator"]')).toBeVisible();

  await page.locator('[data-testid="concept-discard-button"]').click();
  await page.locator('[data-testid="concept-discard-confirm-button"]').click();
  await expect(page.locator('[data-testid="concept-edit-lock-screen"]')).toHaveCount(0);
});
