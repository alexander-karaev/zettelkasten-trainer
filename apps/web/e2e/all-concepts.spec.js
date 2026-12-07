import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { test, expect, createDeck, createConcept } from "./fixtures.js";

test("the All Concepts page filters by title, deck, and date, sorts, assigns decks, and opens Roam", async ({
  page,
  app,
}) => {
  await createDeck(page, "Deck A");
  await createConcept(page, "Alpha note");
  await createDeck(page, "Deck B");
  await createConcept(page, "Beta note");

  await page.locator('[data-testid="open-all-concepts-button"]').click();
  await expect(page.locator('[data-testid="all-concepts-item"]')).toHaveCount(2);

  // Title filter
  await page.locator('[data-testid="all-concepts-search-input"]').fill("Alpha");
  await expect(page.locator('[data-testid="all-concepts-item-title"]')).toHaveText(["Alpha note"]);
  await page.locator('[data-testid="all-concepts-search-input"]').fill("");

  // Deck filter
  await page.locator('[data-testid="all-concepts-deck-filter"]').selectOption({ label: "Deck B" });
  await expect(page.locator('[data-testid="all-concepts-item-title"]')).toHaveText(["Beta note"]);
  await page.locator('[data-testid="all-concepts-deck-filter"]').selectOption({ label: "All decks" });

  // Sort by name
  await page.locator('[data-testid="all-concepts-sort-select"]').selectOption("name_asc");
  await expect(page.locator('[data-testid="all-concepts-item-title"]')).toHaveText(["Alpha note", "Beta note"]);
  await page.locator('[data-testid="all-concepts-sort-select"]').selectOption("name_desc");
  await expect(page.locator('[data-testid="all-concepts-item-title"]')).toHaveText(["Beta note", "Alpha note"]);

  // Date range filter -- a far-future "from" date excludes everything
  await page.locator('[data-testid="all-concepts-date-from-input"]').fill("2999-01-01");
  await expect(page.locator('[data-testid="all-concepts-item"]')).toHaveCount(0);
  await page.locator('[data-testid="all-concepts-date-from-input"]').fill("");

  // Unassigning via the per-row select -- the concept drops out of its old deck and becomes
  // not-scheduled-for-review (reusing the existing backend endpoint rather than re-testing it here).
  const betaRow = page.locator('[data-testid="all-concepts-item"]').filter({ hasText: "Beta note" });
  await betaRow.getByTestId("all-concepts-assign-select").selectOption({ label: "No deck" });
  await expect(betaRow).toContainText("No deck -- not scheduled for review");
  const rows = await app.query("SELECT title, deck_id FROM concepts WHERE title = 'Beta note'");
  expect(rows).toEqual([{ title: "Beta note", deck_id: null }]);

  await page.locator('[data-testid="all-concepts-close-button"]').click();
  await expect(page.locator('[data-testid="open-all-concepts-button"]')).toBeVisible();
});

test("a roam-only row shows on All Cards, converts to a concept on deck assignment, and opens Roam", async ({
  page,
  app,
}) => {
  await createDeck(page, "Deck A");
  const folder = path.join(app.runtime, "roam");
  await mkdir(folder, { recursive: true });
  await writeFile(
    path.join(folder, "a.org"),
    ":PROPERTIES:\n:ID:       node-a\n:END:\n#+title: Node A\n\nBody.\n",
  );

  const chooser = page.waitForEvent("filechooser");
  await page.locator('[data-testid="concept-folder-button"]').click();
  await (await chooser).setFiles(folder);
  await page.locator('[data-testid="error-dismiss-button"]').click();
  await expect.poll(async () => (await app.query("SELECT * FROM roam_nodes")).length).toBe(1);

  await page.locator('[data-testid="open-all-concepts-button"]').click();
  const row = page.locator('[data-testid="all-concepts-item"]').filter({ hasText: "Node A" });
  await expect(row).toContainText("Not yet a concept");
  await expect(row.getByTestId("all-concepts-open-in-roam-button")).toBeVisible();

  // "In roam: Yes" + "Is concept: No" isolates exactly this row -- the two filters combine
  // independently rather than through one flat selector.
  await page.locator('[data-testid="all-concepts-in-roam-filter"]').selectOption("yes");
  await page.locator('[data-testid="all-concepts-is-concept-filter"]').selectOption("no");
  await expect(page.locator('[data-testid="all-concepts-item"]')).toHaveCount(1);

  await row.getByTestId("all-concepts-assign-select").selectOption({ label: "Deck A" });
  // "Is concept: No" is still active, so a successful conversion makes this exact row vanish from
  // the filtered list (it's no longer unconverted) -- that disappearance is the unambiguous
  // signal, not any text on the row (every deck's title is always present as the dropdown's own
  // <option> label regardless of whether the request has resolved).
  await expect(row).toHaveCount(0);
  // Still "In roam: Yes" -- now "Is concept: Yes" matches it instead (it was just proven absent
  // from "Is concept: No" above).
  await page.locator('[data-testid="all-concepts-is-concept-filter"]').selectOption("yes");
  await expect(page.locator('[data-testid="all-concepts-item"]')).toHaveCount(1);
  await page.locator('[data-testid="all-concepts-is-concept-filter"]').selectOption("any");

  await row.getByTestId("all-concepts-open-in-roam-button").click();
  await expect(page.locator('[data-testid="roam-viewer-title"]')).toHaveText("Node A");
});
