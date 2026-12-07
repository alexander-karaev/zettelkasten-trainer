import { test as base, expect } from "@playwright/test";
import { spawn, execFile } from "node:child_process";
import { promisify } from "node:util";
import { cp, mkdir } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";

const exec = promisify(execFile);
const root = fileURLToPath(new URL("../../../", import.meta.url));
const python = path.join(root, ".venv/bin/python");

export const test = base.extend({
  tutorChunkDelay: [0, { option: true }],
  // Serve a private copy of the built app (exposed as app.webRoot) that a test can change, to
  // simulate deploying a new build under an already-open page.
  copyWebRoot: [false, { option: true }],
  // WebKit's page.route() doesn't see requests from a page a service worker controls, and the app's
  // worker takes control of the page immediately (clientsClaim, vite.config.ts) -- so on WebKit,
  // tests that fake server responses would silently hit the real server. Block the worker there,
  // except for tests that exercise it (copyWebRoot, app-update.spec.js).
  serviceWorkers: async ({ browserName, copyWebRoot }, use) => {
    await use(browserName === "webkit" && !copyWebRoot ? "block" : "allow");
  },
  app: async ({ tutorChunkDelay, copyWebRoot }, use, testInfo) => {
    const runtime = testInfo.outputPath("runtime");
    await mkdir(runtime, { recursive: true });
    const webRoot = copyWebRoot ? path.join(runtime, "web") : path.join(root, "apps/web/dist");
    if (copyWebRoot) await cp(path.join(root, "apps/web/dist"), webRoot, { recursive: true });
    const env = {
      ...process.env,
      // Explicitly blank, not merely inherited: a developer shell that exports this machine's real
      // deployed Basic Auth credentials would otherwise gate every request the test harness makes
      // behind a login it never sends. (The repo .env is not read here -- only server/worker
      // main() load it.)
      TRAINER_AUTH_USERNAME: "",
      TRAINER_AUTH_PASSWORD: "",
      TRAINER_MODEL_GATEWAY: "stub",
      PLAYWRIGHT_TUTOR_CHUNK_DELAY: String(tutorChunkDelay),
      TRAINER_DB_PATH: path.join(runtime, "trainer.sqlite3"),
      TRAINER_LEARNING_REPO: path.join(runtime, "learning_repo"),
      TRAINER_LOG_DIR: path.join(runtime, "logs"),
      TRAINER_WEB_ROOT: webRoot,
      TRAINER_SCHEDULER_DESIRED_RETENTION: "0.9",
      TRAINER_SCHEDULER_ENABLE_FUZZ: "false",
      PYTHONPYCACHEPREFIX: path.join(runtime, "pycache"),
    };
    const server = spawn(python, ["-u", "tests/playwright_server.py"], { cwd: root, env });
    let output = "";
    server.stdout.on("data", (chunk) => { output += chunk; });
    server.stderr.on("data", (chunk) => { output += chunk; });
    const stopped = new Promise((resolve) => server.once("exit", resolve));
    try {
      const url = await new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error(`API startup timed out: ${output}`)), 15_000);
        server.once("error", (error) => { clearTimeout(timer); reject(error); });
        server.once("exit", () => { clearTimeout(timer); reject(new Error(`API exited: ${output}`)); });
        server.stdout.on("data", () => {
          const match = output.match(/PLAYWRIGHT_URL=(http:\/\/127\.0\.0\.1:\d+)/);
          if (match) { clearTimeout(timer); resolve(match[1]); }
        });
      });
      await use({
        url, runtime, webRoot,
        worker: async (...args) => {
          const result = await exec(python, ["services/worker/run_worker.py", ...args], { cwd: root, env });
          return JSON.parse(result.stdout);
        },
        query: async (sql) => {
          const result = await exec(python, ["-c", "import sqlite3,json,os,sys; c=sqlite3.connect(os.environ['TRAINER_DB_PATH']); c.row_factory=sqlite3.Row; print(json.dumps([dict(r) for r in c.execute(sys.argv[1])]))", sql], { cwd: root, env });
          return JSON.parse(result.stdout);
        },
      });
    } finally {
      server.kill("SIGTERM");
      await stopped;
      if (testInfo.status !== testInfo.expectedStatus) {
        await testInfo.attach("api-output", { body: output, contentType: "text/plain" });
      }
    }
  },
  page: async ({ page, app }, use) => {
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto(app.url);
    await expect(page.locator('[data-testid="status-line"]')).toContainText("Backend ready");
    await use(page);
    expect(errors, "Uncaught browser JavaScript errors").toEqual([]);
  },
});
export { expect };

// Home shows Decks and Concepts (as tabs on mobile, side by side on desktop); Review is its own
// view, reached only through a deck's Review button (see startReview) and left with Back. So
// "Review" here is a no-op -- callers asking for it are already there -- and any other name first
// leaves the Review view if it's open, then switches tab only where tabs exist.
export async function ensureTab(page, name) {
  if (name !== "Review") {
    const back = page.locator('[data-testid="review-back-button"]');
    if (await back.count()) await back.click();
  }
  const tab = page.getByRole("tab", { name });
  if (await tab.count()) {
    await tab.click();
  }
}

// Points the Concepts panel at a deck via its own deck dropdown, without leaving the home view --
// a deck's Review button would open the Review view instead.
export async function selectDeck(page, title) {
  await ensureTab(page, "Concepts");
  await page.locator('[data-testid="concept-deck-select"]').selectOption({ label: title });
}

// Presses a deck's Review button -- the selected deck's unless a title is given -- which starts or
// resumes that deck's session, as the old Start button did.
export async function startReview(page, deckTitle) {
  await ensureTab(page, "Decks");
  const rows = page.locator('[data-testid="deck-list-item"]');
  const row = deckTitle
    ? rows.filter({ has: page.locator('[data-testid="deck-item-title"]', { hasText: deckTitle }) })
    : page.locator('[data-testid="deck-list-item"][data-selected="true"]');
  await row.locator('[data-testid="deck-review-button"]').click();
  await expect(page.locator('[data-testid="review-view"]')).toBeVisible();
}

// Finish Session closes the session at once and returns home; any chat is graded afterwards in the
// background, so tests that check grades poll for them.
export async function finishSession(page) {
  await page.locator('[data-testid="finish-session-button"]').click();
  await expect(page.locator('[data-testid="review-view"]')).toHaveCount(0);
  await expect(page.locator('[data-testid="home-notice"]')).toContainText("Session finished");
}

export async function createDeck(page, title = "Test Deck") {
  await ensureTab(page, "Decks");
  await page.locator('[data-testid="deck-title-input"]').fill(title);
  await page.locator('[data-testid="deck-create-button"]').click();
  // Checked via the deck row's own data-selected attribute (always present on the Decks panel,
  // which is always the active tab right after creation, or always visible on desktop) rather
  // than the Concepts panel's deck dropdown, which only exists in the DOM while the Concepts tab
  // happens to be active on narrow viewports.
  await expect(
    page.locator('[data-testid="deck-list-item"]').filter({ hasText: title }),
  ).toHaveAttribute("data-selected", "true");
}

export async function createConcept(page, title, markdown = `Note for ${title}`) {
  await ensureTab(page, "Concepts");
  const count = await page.locator('[data-testid="concept-item"]').count();
  await page.locator('[data-testid="concept-title-input"]').fill(title);
  await page.locator('[data-testid="concept-markdown-input"]').fill(markdown);
  await page.locator('[data-testid="concept-save-button"]').click();
  await expect(page.locator('[data-testid="concept-item"]')).toHaveCount(count + 1);
}

export async function prepareReview(page, app, count = 3) {
  await createDeck(page);
  for (let i = 1; i <= count; i++) await createConcept(page, `Concept ${i}`);
  await app.worker();
  await page.locator('[data-testid="refresh-button"]').click();
  await ensureTab(page, "Decks");
  await expect(page.locator('[data-testid="deck-list"]')).toContainText(`${count} due`);
  await startReview(page);
  await expect(page.locator('[data-testid="question-box"]')).toContainText("Concept 1");
}

export async function rate(page, label) {
  await ensureTab(page, "Review");
  await page.locator('[data-testid="show-answer-button"]').click();
  await expect(page.locator('[data-testid="reference-answer"]')).toBeVisible();
  const response = page.waitForResponse((r) => r.url().endsWith("/ratings") && r.request().method() === "POST");
  await page.locator(`[data-testid="rating-button-${label.toLowerCase()}"]`).click();
  expect((await response).ok()).toBeTruthy();
  await expect(page.locator('[data-testid="feedback-box"]')).toHaveText(`${label}: manual rating saved.`);
}

export function noteFile(name, content) {
  return { name, mimeType: "text/plain", buffer: Buffer.from(content) };
}

// A real (1x1 transparent) PNG, so the browser's own file-type sniffing and the app's image/*
// validation both see a genuine image, not a text file wearing a .png extension.
const ONE_PIXEL_PNG_BASE64 =
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=";

export function imageFile(name = "screenshot.png") {
  return { name, mimeType: "image/png", buffer: Buffer.from(ONE_PIXEL_PNG_BASE64, "base64") };
}

// A minimal but structurally valid one-page PDF, so the app's attachment validation and the
// server's content-addressed asset store both see a genuine PDF, not a text file wearing a .pdf
// extension.
const MINIMAL_PDF = `%PDF-1.4
1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj
2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj
3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 3 3]>>endobj
trailer<</Size 4/Root 1 0 R>>
%%EOF`;

export function pdfFile(name = "paper.pdf") {
  return { name, mimeType: "application/pdf", buffer: Buffer.from(MINIMAL_PDF, "utf8") };
}
