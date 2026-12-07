import { test, expect, createDeck, rate, startReview, ensureTab, finishSession } from "./fixtures.js";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const folder = fileURLToPath(new URL("../../../data/rl/", import.meta.url));
const notes = existsSync(folder) ? readdirSync(folder).filter((name) => name.endsWith(".org")).sort().map((name) => {
  const markdown = readFileSync(path.join(folder, name), "utf8");
  return { name, markdown, title: markdown.match(/^#\+title:\s*(.*)$/im)?.[1].trim() || name };
}) : [];
const selected = ["20260313080741-q_learning.org", "vanilla_policy_gradient.org", "baselines_in_policy_gradients.org", "reward_to_go_rl.org"]
  .map((name) => notes.find((note) => note.name === name));

test.describe("real RL note scenarios", () => {
  test.skip(selected.some((note) => !note), "Requires the user's local data/rl notes (not checked into Git)");
  test.setTimeout(120_000);

  // Every real note here has a genuine org-roam :ID:, so none of them can become a concept via
  // direct .org import any more -- indexing ("Choose Folder") and conversion (now
  // All Cards' deck-assign) are separate steps. Indexing the whole folder is idempotent and
  // harmless even when a test only converts a few notes; the rest just sit as unconverted rows.
  async function syncFolder(page, app) {
    await ensureTab(page, "Concepts");
    const chooser = page.waitForEvent("filechooser");
    await page.locator('[data-testid="concept-folder-button"]').click();
    await (await chooser).setFiles(folder);
    await page.locator('[data-testid="error-dismiss-button"]').click();
    await expect
      .poll(async () => (await app.query("SELECT COUNT(*) AS n FROM roam_nodes"))[0].n, { timeout: 30_000 })
      .toBe(notes.length);
  }

  // Several real note titles are substrings of each other (e.g. "Q-learning" and "Trade-offs
  // between Q-learning and Policy Optimization Methods"), so matching by substring (Playwright's
  // default for `hasText` on a string) would pick up more than one row -- this requires the row's
  // title element's text to match exactly instead.
  function exactTitleRow(page, title) {
    const escaped = title.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return page.locator('[data-testid="all-concepts-item"]').filter({
      has: page.locator('[data-testid="all-concepts-item-title"]', { hasText: new RegExp(`^${escaped}$`) }),
    });
  }

  // Selects exactly `files`' rows on All Cards, in that order (bulk-assign processes checked rows
  // in the order they were checked), and bulk-assigns them to `deckTitle` in one action -- the
  // replacement for what a single "Choose Folder" import used to do in one step.
  async function assignToDeck(page, deckTitle, files) {
    await page.locator('[data-testid="open-all-concepts-button"]').click();
    await page.locator('[data-testid="all-concepts-in-roam-filter"]').selectOption("yes");
    await page.locator('[data-testid="all-concepts-is-concept-filter"]').selectOption("no");
    for (const file of files) {
      await exactTitleRow(page, file.title).getByTestId("all-concepts-item-checkbox").check();
    }
    await page.locator('[data-testid="all-concepts-bulk-assign-select"]').selectOption({ label: deckTitle });
    // The bulk-assign control only renders while something is selected -- its disappearance is the
    // signal every assignment in the batch has actually finished. Sequential, one real request per
    // file, so a large batch (e.g. all 25 real notes) needs more than the default timeout.
    await expect(page.locator('[data-testid="all-concepts-bulk-assign-select"]')).toHaveCount(0, { timeout: 60_000 });
    await page.locator('[data-testid="all-concepts-close-button"]').click();
  }

  async function expectConceptTitles(page, expectedTitles) {
    await expect(page.locator('[data-testid="concept-item-title"]')).toHaveCount(expectedTitles.length);
    const actual = await page.locator('[data-testid="concept-item-title"]').allTextContents();
    expect([...actual].sort()).toEqual([...expectedTitles].sort());
  }

  async function start(page, app, files = selected) {
    await createDeck(page, "RL scenario");
    await syncFolder(page, app);
    await assignToDeck(page, "RL scenario", files);
    await app.worker();
    await startReview(page);
    await expect(page.locator('[data-testid="question-box"]')).toContainText(files[0].title);
  }

  // The old app had two separate forms (a "discuss answer" field and a "tutor chat" field) that
  // both posted to the same /tutor-stream endpoint; the rewrite unifies them into one chat surface,
  // so there is now only a single message input/send button regardless of what's being discussed.
  async function discuss(page, message) {
    await page.locator('[data-testid="tutor-message-input"]').fill(message);
    await page.locator('[data-testid="tutor-send-button"]').click();
    await expect(page.locator('[data-testid="tutor-message-input"]')).toHaveValue("");
    await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText(message);
    await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("Stub tutor:");
  }

  test("partial batches of bulk-converted notes accumulate and survive reload", async ({ page, app }) => {
    await createDeck(page, "Selected RL topics");
    await syncFolder(page, app);
    await assignToDeck(page, "Selected RL topics", selected.slice(0, 2));
    await expectConceptTitles(page, selected.slice(0, 2).map((n) => n.title));
    await assignToDeck(page, "Selected RL topics", selected.slice(2));
    const rows = await app.query("SELECT title, markdown FROM concepts ORDER BY title");
    expect(rows).toEqual([...selected.map(({ title, markdown }) => ({ title, markdown }))].sort((a, b) => a.title.localeCompare(b.title)));
    await expect(page.getByRole("alert")).toBeHidden();
    await page.reload();
    await expectConceptTitles(page, selected.map((n) => n.title));
  });

  test("folder picker indexes every org note and excludes editor backups; All Cards converts them all", async ({
    page,
    app,
  }) => {
    await createDeck(page, "All RL notes");
    await syncFolder(page, app);
    await page.locator('[data-testid="open-all-concepts-button"]').click();
    await page.locator('[data-testid="all-concepts-in-roam-filter"]').selectOption("yes");
    await page.locator('[data-testid="all-concepts-is-concept-filter"]').selectOption("no");
    await expect(page.locator('[data-testid="all-concepts-item"]')).toHaveCount(notes.length);
    await page.locator('[data-testid="all-concepts-select-all"]').check();
    await page.locator('[data-testid="all-concepts-bulk-assign-select"]').selectOption({ label: "All RL notes" });
    await expect(page.locator('[data-testid="all-concepts-bulk-assign-select"]')).toHaveCount(0, { timeout: 60_000 });
    await page.locator('[data-testid="all-concepts-close-button"]').click();
    const rows = await app.query("SELECT title, markdown FROM concepts ORDER BY title");
    expect(rows).toHaveLength(notes.length);
    for (const note of notes) expect(rows).toContainEqual({ title: note.title, markdown: note.markdown });
    await app.worker();
    expect(await app.query("SELECT * FROM prepared_questions")).toHaveLength(notes.length);
    await startReview(page);
    await expect(page.locator('[data-testid="question-box"]')).toContainText("ordinary question");
  });

  test("explicit title wins over the imported file's own directive", async ({ page, app }) => {
    // A plain (non-roam) fixture -- real RL notes all carry a genuine org-roam :ID: now, so they
    // can no longer be imported directly at all; this is purely about
    // importConceptFiles' title-override behavior, unrelated to roam.
    await createDeck(page, "Renamed topic");
    await page.locator('[data-testid="concept-title-input"]').fill("My revision");
    const markdown = "#+title: Original directive title\nBody text";
    await page.locator('[data-testid="concept-file-input"]').setInputFiles({
      name: "note.txt",
      mimeType: "text/plain",
      buffer: Buffer.from(markdown),
    });
    await expect(page.locator('[data-testid="concept-import-status"]')).toContainText("1 of 1");
    expect(await app.query("SELECT title, markdown FROM concepts")).toEqual([{ title: "My revision", markdown }]);
  });

  test("mixed manual and tutor review keeps chats separate and assesses only once", async ({ page, app }) => {
    await start(page, app);
    await rate(page, "Hard");
    await expect(page.locator('[data-testid="question-box"]')).toContainText(selected[1].title);
    await discuss(page, "A good explanation: collect trajectories and estimate the policy gradient.");
    await page.locator('[data-testid="next-question-button"]').click();
    await expect(page.locator('[data-testid="question-box"]')).toContainText(selected[2].title);
    await discuss(page, "Why can a state-dependent baseline reduce variance?");
    await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("reduce variance");
    await expect(page.locator('[data-testid="tutor-transcript"]')).not.toContainText("collect trajectories");
    await rate(page, "Easy");
    await expect(page.locator('[data-testid="question-box"]')).toContainText(selected[3].title);
    // selected[0] (Hard) and selected[2] (Easy) are both manually resolved now and must no longer
    // appear in the list -- their revealed answers stay available to the tutor as history for this
    // concept's future reviews, but re-showing them here would let the user re-read an answer they
    // already saw. Only selected[1] (discussed but never manually rated, still pending the async
    // evaluator) and the newly-active selected[3] remain visible.
    await expect(page.locator('[data-testid="presentation-item"]')).toHaveCount(2);
    await page.locator('[data-testid="presentation-item"]').first().click();
    await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("collect trajectories");
    await expect(page.locator('[data-testid="tutor-transcript"]')).not.toContainText("reduce variance");
    await finishSession(page);
    // Manual ratings (Hard, Easy) score their concept at rating time; finishing the session grades
    // the tutor-only discussion (never manually rated) in the background right away -- no worker
    // run needed.
    await expect.poll(async () => (await app.query("SELECT * FROM assessments")).length).toBe(3);
    const assessments = await app.query("SELECT c.title, a.scheduling_signal_json FROM assessments a JOIN concepts c USING(concept_id)");
    expect(assessments.map((r) => [r.title, JSON.parse(r.scheduling_signal_json).label]))
      .toEqual(expect.arrayContaining([[selected[0].title, "Hard"], [selected[1].title, "Good"], [selected[2].title, "Easy"]]));
    expect(assessments).toHaveLength(3);
    // These concepts come from org-roam nodes, and the roam graph isn't event-sourced: the rebuild
    // replays review history correctly but then refuses to report success until the folder is
    // resynced (projector.py's unresolved-roam guard).
    await expect(app.worker("--rebuild-projection")).rejects.toThrow(/not indexed in this database/);
    expect(await app.query("SELECT * FROM schedule_decisions")).toHaveLength(3);
    expect(await app.query("SELECT * FROM tutor_messages")).toHaveLength(4);
    await syncFolder(page, app);
  });

  for (const [label, answer] of [
    ["Again", "My answer is wrong: I cannot recall the Q-learning update."],
    ["Hard", "This is hard: I recall a TD target but need help with the update."],
    ["Good", "A good answer uses the reward plus discounted maximum next action value."],
    ["Easy", "This is easy: Q-learning bootstraps from the greedy next action value."],
  ]) {
    test(`tutor discussion receives ${label} evaluation at stop, without an early schedule`, async ({ page, app }) => {
      await start(page, app, [selected[0]]);
      await discuss(page, answer);
      expect(await app.query("SELECT * FROM schedule_decisions")).toHaveLength(0);
      await finishSession(page);
      // Finishing grades the tutor-only discussion in the background right away -- no worker run.
      await expect.poll(async () => (await app.query("SELECT * FROM assessments")).length).toBe(1);
      const assessments = await app.query("SELECT scheduling_signal_json FROM assessments");
      expect(assessments).toHaveLength(1);
      expect(JSON.parse(assessments[0].scheduling_signal_json).label).toBe(label);
      expect(await app.query("SELECT * FROM schedule_decisions")).toHaveLength(1);
    });
  }

  test("questions generated after an empty start become available on the next Start", async ({ page, app }) => {
    await createDeck(page, "Pending RL generation");
    await syncFolder(page, app);
    await assignToDeck(page, "Pending RL generation", selected.slice(0, 2));
    await startReview(page);
    await expect(page.locator('[data-testid="question-box"]')).toHaveText("Session finished -- nothing left to review in this deck right now.");
    await app.worker();
    await startReview(page);
    await expect(page.locator('[data-testid="question-box"]')).toContainText(selected[0].title);
    await rate(page, "Good");
    await expect(page.locator('[data-testid="question-box"]')).toContainText(selected[1].title);
  });

  test.describe("background tutor generation", () => {
    test.use({ tutorChunkDelay: 1 });
    test("switch focus while streaming, return to the completed original chat", async ({ page, app }) => {
      await start(page, app, selected.slice(0, 2));
      await page.locator('[data-testid="tutor-message-input"]').fill("Explain the Q-learning TD target.");
      const completed = page.waitForResponse((r) => r.url().endsWith("/tutor-stream")).then((r) => r.finished());
      await page.locator('[data-testid="tutor-send-button"]').click();
      await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("Stub tutor:");
      expect((await app.query("SELECT status FROM tutor_jobs"))[0].status).toBe("running");
      await page.locator('[data-testid="next-question-button"]').click();
      await expect(page.locator('[data-testid="question-box"]')).toContainText(selected[1].title);
      await expect(page.locator('[data-testid="tutor-transcript"]')).not.toContainText("Q-learning TD target");
      await completed;
      await expect(page.locator('[data-testid="tutor-message-input"]')).toHaveValue("");
      await expect(page.locator('[data-testid="question-box"]')).toContainText(selected[1].title);
      await expect(page.locator('[data-testid="tutor-transcript"]')).not.toContainText("Q-learning TD target");
      await page.locator('[data-testid="presentation-item"]').first().click();
      await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("Q-learning TD target");
      await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("then answer in your own words.");
      expect(await app.query("SELECT * FROM tutor_messages")).toHaveLength(2);
    });
  });
});
