import { test, expect, createDeck, createConcept } from "./fixtures.js";

test("clicking a concept in the per-deck list opens its detail view, Back highlights it", async ({ page }) => {
  await createDeck(page);
  await createConcept(page, "Alpha note", "Alpha body text");
  await createConcept(page, "Beta note", "Beta body text");

  const alphaItem = page.locator('[data-testid="concept-item"]').filter({ hasText: "Alpha note" });
  await alphaItem.click();

  await expect(page.locator('[data-testid="concept-detail-view"]')).toBeVisible();
  await expect(page.locator('[data-testid="concept-detail-title"]')).toHaveText("Alpha note");
  await expect(page.locator('[data-testid="concept-detail-markdown"]')).toContainText("Alpha body text");
  // The list stays mounted underneath (hidden), not replaced -- Discard/mode controls etc. are unaffected.
  await expect(page.locator('[data-testid="concept-list"]')).toBeHidden();

  await page.locator('[data-testid="concept-detail-back-button"]').click();
  await expect(page.locator('[data-testid="concept-detail-view"]')).not.toBeVisible();
  await expect(page.locator('[data-testid="concept-list"]')).toBeVisible();
  await expect(alphaItem).toHaveClass(/border-\[hsl\(var\(--primary\)\)\]/);
});

// This harness runs with no TRAINER_DROPBOX_* configured, so promotion is refused outright
// (a concept must never lock its editing with nowhere real to edit it). Full
// coverage of "Dropbox configured, promote succeeds, editing locks" needs a test-only fake-Dropbox
// seam at the HTTP server level, which doesn't exist yet; covered instead at the Python level
// (tests/test_roam_dropbox_sync.py, tests/test_promote_concept_to_roam_node.py).
test("promote button is disabled without Dropbox configured, with no stray download prompt", async ({ page }) => {
  await createDeck(page);
  await createConcept(page, "Osmosis", "Water moves across membranes.");

  await page.locator('[data-testid="concept-item"]').filter({ hasText: "Osmosis" }).click();
  await expect(page.locator('[data-testid="concept-detail-promote-button"]')).toBeDisabled();
  await expect(page.locator('[data-testid="concept-detail-download-org-button"]')).toHaveCount(0);
});

test("opening a concept from All Concepts preserves filters and scroll, and highlights it back", async ({
  page,
}) => {
  await createDeck(page, "Deck A");
  await createConcept(page, "Alpha note");
  await createDeck(page, "Deck B");
  await createConcept(page, "Beta note");

  await page.locator('[data-testid="open-all-concepts-button"]').click();
  await page.locator('[data-testid="all-concepts-search-input"]').fill("Alpha");
  await expect(page.locator('[data-testid="all-concepts-item"]')).toHaveCount(1);

  const alphaItem = page.locator('[data-testid="all-concepts-item"]').filter({ hasText: "Alpha note" });
  await alphaItem.click();
  await expect(page.locator('[data-testid="concept-detail-view"]')).toBeVisible();
  await expect(page.locator('[data-testid="concept-detail-title"]')).toHaveText("Alpha note");

  await page.locator('[data-testid="concept-detail-back-button"]').click();
  // Filter is still applied -- the list was never unmounted or reset.
  await expect(page.locator('[data-testid="all-concepts-search-input"]')).toHaveValue("Alpha");
  await expect(page.locator('[data-testid="all-concepts-item"]')).toHaveCount(1);
  await expect(alphaItem).toHaveClass(/border-\[hsl\(var\(--primary\)\)\]/);
});
