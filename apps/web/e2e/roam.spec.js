import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { test, expect, createDeck, ensureTab, startReview } from "./fixtures.js";

// The stray "/" in "numerator/denominator" before the link regression-tests a bug where a single
// unmatched slash on the same line paired with the "/" inside the link's own injected </a> closing
// tag, so the italic regex (run as a later sequential pass) mismatched across the two and mangled
// the link into visible raw attribute text instead of leaving it as a real anchor.
const NODE_A =
  ":PROPERTIES:\n:ID:       node-a\n:END:\n#+title: Node A\n\n" +
  "A ratio like numerator/denominator, and links to [[id:node-b][Node B]].\n";
const NODE_B = ":PROPERTIES:\n:ID:       node-b\n:END:\n#+title: Node B\n\nBody of node B.\n";
const PLAIN_ORG = "#+title: Plain note\n\nNo roam id here.\n";

test("importing an org-roam folder indexes the graph without creating concepts; assigning a deck on All Cards converts a node, and the Roam Viewer navigates it", async ({
  page,
  app,
}) => {
  await createDeck(page);
  const folder = path.join(app.runtime, "roam");
  await mkdir(folder, { recursive: true });
  await writeFile(path.join(folder, "a.org"), NODE_A);
  await writeFile(path.join(folder, "b.org"), NODE_B);
  await writeFile(path.join(folder, "plain.org"), PLAIN_ORG);

  const chooser = page.waitForEvent("filechooser");
  await page.locator('[data-testid="concept-folder-button"]').click();
  await (await chooser).setFiles(folder);

  // .org files no longer convert to concepts directly from the concept panel -- a popup points at
  // the All Cards page instead, and nothing gets created. The folder's roam-sync side effect
  // (indexing node-a and node-b; plain.org has no :ID: so it's never indexed at all) still runs
  // independently -- poll rather than assert immediately, since it's a separate, unawaited request.
  await expect(page.locator('[data-testid="concept-import-status"]')).toContainText("All Cards");
  await expect(page.locator('[data-testid="error-popup-message"]')).toContainText("All Cards");
  await page.locator('[data-testid="error-dismiss-button"]').click();
  await expect(page.locator('[data-testid="concept-item"]')).toHaveCount(0);
  await expect
    .poll(async () => (await app.query("SELECT * FROM roam_nodes")).length)
    .toBe(2);

  // Converts node-a to a concept via All Cards' deck-assign dropdown -- the only path now. node-b
  // is deliberately left unconverted; graph navigation below works off roam_nodes directly and
  // doesn't need it to be a concept.
  await page.locator('[data-testid="open-all-concepts-button"]').click();
  await page.locator('[data-testid="all-concepts-is-concept-filter"]').selectOption("no");
  const unconvertedNodeA = page.locator('[data-testid="all-concepts-item"]').filter({ hasText: "Node A" });
  await expect(unconvertedNodeA).toContainText("Not yet a concept");
  await unconvertedNodeA.getByTestId("all-concepts-assign-select").selectOption({ label: "Test Deck" });
  // "Is concept: No" is still active, so a successful conversion makes this exact row vanish from
  // the filtered list (it's no longer unconverted) -- that disappearance is the unambiguous signal,
  // not any text on the row (every deck's title is always present as the dropdown's own <option>
  // label regardless of whether the request has resolved yet).
  await expect(unconvertedNodeA).toHaveCount(0);
  await page.locator('[data-testid="all-concepts-close-button"]').click();

  const nodeAItem = page.locator('[data-testid="concept-item"]').filter({ hasText: "Node A" });
  await expect(nodeAItem.getByTestId("concept-open-in-roam-button")).toBeVisible();

  await nodeAItem.getByTestId("concept-open-in-roam-button").click();
  await expect(page.locator('[data-testid="roam-viewer-title"]')).toHaveText("Node A");
  const content = page.locator('[data-testid="roam-viewer-content"]');
  await expect(content).toContainText("numerator/denominator");
  // Regression check: the link renders as a real anchor, not leaked raw HTML attribute text.
  await expect(content.locator('a[data-roam-node-id="node-b"]')).toHaveText("Node B");
  await expect(content).not.toContainText("data-roam-node-id=\"node-b\">");
  await expect(page.locator('[data-testid="roam-viewer-node"][data-roam-node-id="node-b"]')).toBeVisible();

  await page.locator('[data-testid="roam-viewer-node"][data-roam-node-id="node-b"]').click();
  await expect(page.locator('[data-testid="roam-viewer-title"]')).toHaveText("Node B");
  await expect(page.locator('[data-testid="roam-viewer-back-button"]')).toBeEnabled();

  await expect(page.locator('[data-testid="roam-viewer-forward-button"]')).toBeDisabled();
  await page.locator('[data-testid="roam-viewer-back-button"]').click();
  await expect(page.locator('[data-testid="roam-viewer-title"]')).toHaveText("Node A");

  // Forward replays the step just undone by Back, like a browser's forward button.
  await expect(page.locator('[data-testid="roam-viewer-forward-button"]')).toBeEnabled();
  await page.locator('[data-testid="roam-viewer-forward-button"]').click();
  await expect(page.locator('[data-testid="roam-viewer-title"]')).toHaveText("Node B");
  await page.locator('[data-testid="roam-viewer-back-button"]').click();
  await expect(page.locator('[data-testid="roam-viewer-title"]')).toHaveText("Node A");

  await page.locator('[data-testid="roam-viewer-close-button"]').click();
  await expect(page.locator('[data-testid="roam-viewer-title"]')).toHaveCount(0);

  // The Review panel also offers "Open in Roam" for whichever question is currently active --
  // present only when that question's concept has a roam_node_id (Node A/B, not Plain note).
  await app.worker();
  await page.locator('[data-testid="refresh-button"]').click();
  await ensureTab(page, "Review");
  await startReview(page);
  await expect(page.locator('[data-testid="question-box"]')).not.toContainText("Select a deck");
  // Only the questions presented so far in this session appear in the Active Questions list --
  // click Next until Node A's own question has been presented (there are only 3 concepts total).
  const nodeAQuestion = page.locator('[data-testid="presentation-item"]').filter({ hasText: "Node A" });
  for (let i = 0; i < 3 && !(await nodeAQuestion.count()); i += 1) {
    await page.locator('[data-testid="next-question-button"]').click();
  }
  await nodeAQuestion.click();
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Node A");
  await page.locator('[data-testid="review-open-in-roam-button"]').click();
  await expect(page.locator('[data-testid="roam-viewer-title"]')).toHaveText("Node A");
});
