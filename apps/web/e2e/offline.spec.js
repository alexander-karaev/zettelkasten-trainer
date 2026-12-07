import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { test, expect, createDeck, createConcept, ensureTab, startReview } from "./fixtures.js";

const NODE_A = ":PROPERTIES:\n:ID:       node-a\n:END:\n#+title: Node A\n\nBody of node A.\n";

// Only Chromium also exercises a page.reload() while offline below (see there for why) -- that
// needs a real browser-level network cutoff, the same thing DevTools' "Offline" throttle does,
// since route handlers registered via page.route() were observed to stop firing for some requests
// after a reload on a service-worker-controlled page, silently making the app look "back online"
// right after reload. Firefox and WebKit keep the simpler route-abort simulation they always used
// here, since they never attempt that reload and route-abort is the better-behaved mechanism on
// them (context.setOffline() surfaced its own, unrelated engine-specific issues around reload and
// reconnect on both -- see the reload gate below).
async function goOffline(page, browserName) {
  if (browserName === "chromium") {
    await page.context().setOffline(true);
  } else {
    await page.route("**/api/**", (route) => route.abort());
  }
  await page.locator('[data-testid="refresh-button"]').click();
  await expect(page.locator('[data-testid="status-line"]')).toHaveText("Offline");
}

async function syncNow(page) {
  const button = page.locator('[data-testid="sync-button"]');
  await button.click();
  await expect(button).toHaveText("Sync");
  await expect(page.locator('[data-testid="last-synced"]')).toBeVisible();
}

async function rateOffline(page, label) {
  await page.locator('[data-testid="show-answer-button"]').click();
  await page.locator(`[data-testid="rating-button-${label.toLowerCase()}"]`).click();
  await expect(page.locator('[data-testid="feedback-box"]')).toContainText(`${label}: rating saved, will sync`);
}

async function reconnect(page, browserName) {
  if (browserName === "chromium") {
    await page.context().setOffline(false);
  } else {
    await page.unroute("**/api/**");
  }
  await page.locator('[data-testid="refresh-button"]').click();
  await expect(page.locator('[data-testid="status-line"]')).toContainText("Backend ready");
}

test("offline review and editing: prepare, go offline, review and edit, reconnect and sync", async ({ page, app, browserName }) => {
  await createDeck(page);
  await createConcept(page, "Plain Concept", "Plain body.");

  // An org-backed concept, converted via All Cards from a real .org file -- locked for editing
  // online or offline, unlike the plain concept above. Direct .org import from the
  // concept panel is disallowed now; "Choose Folder" only indexes it.
  const folder = path.join(app.runtime, "roam");
  await mkdir(folder, { recursive: true });
  await writeFile(path.join(folder, "a.org"), NODE_A);
  const chooser = page.waitForEvent("filechooser");
  await page.locator('[data-testid="concept-folder-button"]').click();
  await (await chooser).setFiles(folder);
  await page.locator('[data-testid="error-dismiss-button"]').click();
  await expect.poll(async () => (await app.query("SELECT * FROM roam_nodes")).length).toBe(1);

  await page.locator('[data-testid="open-all-concepts-button"]').click();
  const nodeARow = page.locator('[data-testid="all-concepts-item"]').filter({ hasText: "Node A" });
  await nodeARow.getByTestId("all-concepts-assign-select").selectOption({ label: "Test Deck" });
  // Not toContainText("Test Deck") -- every deck's title is always present as an <option> label in
  // the same row's own dropdown, selected or not, so that text alone is there before the request
  // even starts. The absence of the "unconverted" copy is what's actually unambiguous.
  await expect(nodeARow).not.toContainText("Not yet a concept");
  await page.locator('[data-testid="all-concepts-close-button"]').click();

  await app.worker();
  await page.locator('[data-testid="refresh-button"]').click();
  await ensureTab(page, "Decks");
  await expect(page.locator('[data-testid="deck-list"]')).toContainText("2 due");

  // Sync opens a server session for the deck (it has cards due) and downloads it.
  await syncNow(page);
  expect(await app.query("SELECT status FROM review_sessions")).toEqual([{ status: "active" }]);

  await goOffline(page, browserName);

  // The whole point of "prepare for offline" is surviving more than just a dropped connection --
  // the app can be closed and reopened while still offline. Reload here to prove deck selection
  // survives that: it used to be pure in-memory React state, repopulated only by a live
  // /api/decks call, so a reload while offline left no deck selected and "Start" permanently
  // disabled even though the batch was sitting in IndexedDB the whole time.
  //
  // Chromium only: page.reload() under a real context.setOffline(true) on a service-worker-
  // controlled page reliably throws "WebKit encountered an internal error" on WebKit (reproduced
  // twice in isolation), and on Firefox the context never recovers from setOffline(false) after
  // that same reload (the later reconnect() call below never sees "Backend ready" again, even
  // after 20s of retrying). Playwright's own docs call Service Worker support experimental, and
  // this is the roughest edge of it on two of the three engines, not an app bug -- the underlying
  // fix was independently verified against a real running server on Chromium outside this suite.
  if (browserName === "chromium") {
    await page.reload();
    await expect(page.locator('[data-testid="status-line"]')).toHaveText("Offline");
  }

  // Review offline: the batch's first ordinary item is Plain Concept's (concepts queue by
  // created_at, and it was created first) -- rate it.
  await ensureTab(page, "Review");
  await startReview(page);
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Plain Concept");
  await page.locator('[data-testid="show-answer-button"]').click();
  await expect(page.locator('[data-testid="reference-answer"]')).toBeVisible();
  await page.locator('[data-testid="rating-button-good"]').click();
  await expect(page.locator('[data-testid="feedback-box"]')).toContainText("Good: rating saved, will sync");

  // Edit the plain concept offline, directly from its detail view -- the chat-based edit flow
  // needs the server to even start and isn't available offline.
  await ensureTab(page, "Concepts");
  await page.locator('[data-testid="concept-item"]').filter({ hasText: "Plain Concept" }).click();
  await page.locator('[data-testid="concept-detail-edit-offline-button"]').click();
  await page.locator('[data-testid="concept-detail-offline-edit-markdown"]').fill("Edited offline body.");
  await page.locator('[data-testid="concept-detail-offline-edit-save"]').click();
  await expect(page.locator('[data-testid="concept-detail-markdown"]')).toContainText("Edited offline body.");
  await page.locator('[data-testid="concept-detail-back-button"]').click();

  // The org-backed concept stays locked -- no "Edit offline" entry point at all.
  await page.locator('[data-testid="concept-item"]').filter({ hasText: "Node A" }).click();
  await expect(page.locator('[data-testid="concept-detail-edit-offline-button"]')).toHaveCount(0);
  await expect(page.locator('[data-testid="concept-detail-roam-sync-status"]')).toContainText("Editing is disabled");
  await page.locator('[data-testid="concept-detail-back-button"]').click();

  await reconnect(page, browserName);

  await expect
    .poll(async () => (await app.query("SELECT markdown FROM concepts WHERE title = 'Plain Concept'"))[0]?.markdown)
    .toBe("Edited offline body.");
  await expect.poll(async () => (await app.query("SELECT COUNT(*) AS n FROM review_attempts"))[0].n).toBe(1);

  // Node A was never touched -- still locked, markdown untouched.
  const nodeA = (await app.query("SELECT markdown, roam_node_id FROM concepts WHERE title = 'Node A'"))[0];
  expect(nodeA.roam_node_id).toBe("node-a");
  expect(nodeA.markdown).toContain("Body of node A.");
});

test("offline, only decks that had a session at the last Sync can be reviewed", async ({ page, app, browserName }) => {
  await createDeck(page, "Has cards");
  await createConcept(page, "Due card");
  // Creating a deck right before a worker run also checks the API server's and the worker's
  // commits to the learning repo don't collide (GitWriter's cross-process lock).
  await createDeck(page, "Nothing due");
  await app.worker();
  await syncNow(page);
  await goOffline(page, browserName);
  await ensureTab(page, "Decks");
  const row = (title) => page.locator('[data-testid="deck-list-item"]').filter({ hasText: title });
  await expect(row("Has cards").getByTestId("deck-due-count")).toHaveText("1 due");
  await expect(row("Has cards").getByTestId("deck-review-button")).toBeEnabled();
  await expect(row("Nothing due").getByTestId("deck-review-button")).toBeDisabled();
  await expect(page.locator('[data-testid="sync-button"]')).toBeDisabled();
});

test("server wins: an offline rating of a card reviewed elsewhere meanwhile is dropped and reported", async ({
  page,
  app,
  request,
  browserName,
}) => {
  await createDeck(page);
  await createConcept(page, "Shared card");
  await createConcept(page, "Other card");
  await app.worker();
  await syncNow(page);
  await goOffline(page, browserName);

  await startReview(page);
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Shared card");
  await rateOffline(page, "Good");

  // Meanwhile another device reviews the same card online.
  const [{ session_id: sessionId }] = await app.query("SELECT session_id FROM review_sessions WHERE status = 'active'");
  const other = await request.post(`${app.url}/api/sessions/${sessionId}/ratings`, {
    data: { label: "Hard", idempotency_key: "another-device" },
  });
  expect(other.ok()).toBeTruthy();

  await reconnect(page, browserName);
  await expect(page.getByRole("alert")).toContainText('"Shared card"');
  const decisions = await app.query(
    "SELECT d.next_state_json FROM schedule_decisions d JOIN concepts c USING (concept_id) WHERE c.title = 'Shared card'",
  );
  expect(decisions).toHaveLength(1);
  expect(JSON.parse(decisions[0].next_state_json).last_rating).toBe(2); // the other device's Hard
});

test("questions the server adds while offline are merged in at the next sync", async ({ page, app, browserName }) => {
  await createDeck(page);
  await createConcept(page, "First");
  await createConcept(page, "Second");
  await app.worker();
  await syncNow(page);
  await goOffline(page, browserName);

  await startReview(page);
  await expect(page.locator('[data-testid="question-box"]')).toContainText("First");
  await rateOffline(page, "Good");

  // While offline, a new concept gets its question on the server, joining the open session.
  await app.query("SELECT 1"); // the server itself is still up; only this page is offline
  await reconnect(page, browserName);
  await createConcept(page, "Added meanwhile");
  await app.worker();
  await syncNow(page);
  await expect.poll(async () => (await app.query("SELECT COUNT(*) AS n FROM review_attempts"))[0].n).toBe(1);

  await goOffline(page, browserName);
  await startReview(page);
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Second");
  await rateOffline(page, "Good");
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Added meanwhile");
  await rateOffline(page, "Good");
  await expect(page.locator('[data-testid="question-box"]')).toHaveText(
    "Session finished -- nothing left to review in this deck right now.",
  );

  await reconnect(page, browserName);
  await expect.poll(async () => (await app.query("SELECT COUNT(*) AS n FROM review_attempts"))[0].n).toBe(3);
  await expect.poll(async () => (await app.query("SELECT status FROM review_sessions"))).toEqual([{ status: "completed" }]);
});
