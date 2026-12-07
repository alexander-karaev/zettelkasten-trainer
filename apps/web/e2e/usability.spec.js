import { test, expect, createDeck, ensureTab, prepareReview, noteFile } from "./fixtures.js";

test("form controls have accessible names for screen readers", async ({ page }) => {
  await expect(page.locator('[data-testid="deck-title-input"]')).toHaveAccessibleName(/\S/);
  // The concept ingestion fields only exist once a deck exists for a concept to belong to (see
  // "it doesn't make sense to have ingestion forms when a deck isn't selected"), so they need a
  // deck set up first rather than being checkable on the empty landing page.
  await createDeck(page);
  for (const selector of [
    '[data-testid="concept-title-input"]',
    '[data-testid="concept-markdown-input"]',
    '[data-testid="concept-extension-input"]',
  ]) {
    await expect(page.locator(selector)).toHaveAccessibleName(/\S/);
  }
});

// The tutor chat input only exists once a session has an active, not-yet-manually-rated
// presentation to discuss -- unlike the always-present deck/concept fields above, so it needs a
// live review session set up first rather than being checkable on the empty landing page.
test("tutor chat input has an accessible name once a review session is active", async ({ page, app }) => {
  await prepareReview(page, app, 1);
  await ensureTab(page, "Review");
  await expect(page.locator('[data-testid="tutor-message-input"]')).toHaveAccessibleName(/\S/);
});

test("disabled Save is visibly distinct from enabled Save", async ({ page }) => {
  await createDeck(page);
  const button = page.locator('[data-testid="concept-save-button"]');
  await expect(button).toBeDisabled();
  const disabledOpacity = await button.evaluate((node) => Number(getComputedStyle(node).opacity));
  await page.locator('[data-testid="concept-title-input"]').fill("Title");
  await page.locator('[data-testid="concept-markdown-input"]').fill("Note");
  await expect(button).toBeEnabled();
  const enabledOpacity = await button.evaluate((node) => Number(getComputedStyle(node).opacity));
  expect(disabledOpacity).toBeLessThan(enabledOpacity);
});

test("long imported filenames and deck names wrap within the mobile viewport", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 900 });
  const longTitle = "A".repeat(100);
  await createDeck(page, longTitle);
  await ensureTab(page, "Concepts");
  await page.locator('[data-testid="concept-file-input"]').setInputFiles(noteFile(`${"long_filename_".repeat(10)}.txt`, "A note"));
  await expect(page.locator('[data-testid="concept-import-status"]')).toContainText("1 of 1");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
});

test("keyboard-only manual entry saves a concept through the form", async ({ page }) => {
  await page.locator('[data-testid="deck-title-input"]').focus();
  await page.keyboard.type("Keyboard deck");
  await page.keyboard.press("Enter");
  await expect(page.locator('[data-testid="deck-list-item"]').filter({ hasText: "Keyboard deck" })).toHaveAttribute("data-selected", "true");
  await page.locator('[data-testid="concept-title-input"]').focus();
  await page.keyboard.type("Keyboard concept");
  await page.locator('[data-testid="concept-markdown-input"]').focus();
  await page.keyboard.type("Keyboard note");
  // WebKit's default Tab order skips buttons (macOS Safari's "Text fields and
  // lists only" keyboard-navigation setting), so focus the button directly
  // rather than relying on Tab to reach it across engines.
  await page.locator('[data-testid="concept-save-button"]').focus();
  await page.keyboard.press("Enter");
  await expect(page.locator('[data-testid="concept-list"]')).toContainText("Keyboard concept");
});

// Enter is punctuation in a long written answer, not "send": it inserts a newline in both chats,
// and only the Send button sends.
test("Enter starts a new line in the tutor chat; only Send sends", async ({ page, app }) => {
  await prepareReview(page, app, 1);
  const input = page.locator('[data-testid="tutor-message-input"]');
  await input.fill("line one");
  await input.press("Enter");
  await input.pressSequentially("line two");
  await expect(input).toHaveValue("line one\nline two");
  await page.waitForTimeout(500);
  await expect(page.locator('[data-testid="tutor-transcript"]')).not.toContainText("line one");
  await page.locator('[data-testid="tutor-send-button"]').click();
  await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("Stub tutor:");
  await expect(input).toHaveValue("");
});

test("Enter starts a new line in the concept chat; only Send sends", async ({ page }) => {
  await createDeck(page, "Notes");
  await ensureTab(page, "Concepts");
  await page.locator('[data-testid="concept-mode-chat-button"]').click();
  const input = page.locator('[data-testid="concept-chat-message-input"]');
  await input.fill("line one");
  await input.press("Enter");
  await input.pressSequentially("line two");
  await expect(input).toHaveValue("line one\nline two");
  await page.waitForTimeout(500);
  await expect(page.locator('[data-testid="concept-chat-message"]')).toHaveCount(0);
  await page.locator('[data-testid="concept-chat-send-button"]').click();
  await expect(page.locator('[data-testid="concept-chat-message"]')).toHaveCount(2);
});

// On a phone the buttons stack in a column to the right of the message box, so the box gets most
// of the width instead of sharing a row with three buttons.
for (const [name, open, prefix] of [
  ["tutor chat", async (page, app) => prepareReview(page, app, 1), "tutor"],
  [
    "concept chat",
    async (page) => {
      await createDeck(page, "Notes");
      await ensureTab(page, "Concepts");
      await page.locator('[data-testid="concept-mode-chat-button"]').click();
    },
    "concept-chat",
  ],
]) {
  test(`the ${name} buttons stack to the right of a wide message box on a phone`, async ({ page, app }) => {
    await page.setViewportSize({ width: 412, height: 900 });
    await open(page, app);
    const input = await page.locator(`[data-testid="${prefix}-message-input"]`).boundingBox();
    const buttons = [];
    for (const id of ["photo-button", "image-button", "send-button"]) {
      buttons.push(await page.locator(`[data-testid="${prefix}-${id}"]`).boundingBox());
    }
    for (const button of buttons) expect(button.x).toBeGreaterThanOrEqual(input.x + input.width);
    expect(buttons[0].y).toBeLessThan(buttons[1].y);
    expect(buttons[1].y).toBeLessThan(buttons[2].y);
    expect(input.width).toBeGreaterThan(412 * 0.6);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(412);
  });
}

// The on-screen keyboard shrinks the visible area (the page asks for resizes-content); the focused
// message box must scroll back into view above it rather than staying hidden behind it.
test("the focused message box scrolls back into view when the keyboard shrinks the screen", async ({ page, app }) => {
  await page.setViewportSize({ width: 412, height: 900 });
  await prepareReview(page, app, 1);
  const input = page.locator('[data-testid="tutor-message-input"]');
  const keyboardOpens = async () => {
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.setViewportSize({ width: 412, height: 900 });
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.setViewportSize({ width: 412, height: 300 });
  };
  // Without focus nothing scrolls: the box is below the shrunken screen.
  await keyboardOpens();
  await expect(input).not.toBeInViewport();
  await input.evaluate((node) => node.focus({ preventScroll: true }));
  await keyboardOpens();
  await expect(input).toBeInViewport();
  await expect(page.locator('[data-testid="tutor-send-button"]')).toBeInViewport();
});

test("the page lets the on-screen keyboard resize the content", async ({ page }) => {
  await expect(page.locator('meta[name="viewport"]')).toHaveAttribute("content", /interactive-widget=resizes-content/);
});
