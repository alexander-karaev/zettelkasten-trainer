import { test, expect, createDeck, createConcept, noteFile, selectDeck } from "./fixtures.js";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";

test("empty app loads without script errors and validates manual concept entry", async ({ page, app }) => {
  await expect(page.locator('[data-testid="deck-count"]')).toHaveText("0");
  // With no deck to hold it, the ingestion UI doesn't make sense -- an empty-state message shows
  // instead of a save button a user could click with nowhere for the concept to go.
  await expect(page.locator('[data-testid="concept-no-decks"]')).toBeVisible();
  await expect(page.locator('[data-testid="concept-save-button"]')).toHaveCount(0);
  // Review is only reachable through a deck's own Review button, so with no deck there is no way
  // to start a session at all.
  await expect(page.locator('[data-testid="deck-review-button"]')).toHaveCount(0);
  expect(await app.query("SELECT * FROM review_sessions")).toEqual([]);
  await createDeck(page);
  await page.locator('[data-testid="concept-title-input"]').fill("Title only");
  await expect(page.locator('[data-testid="concept-save-button"]')).toBeDisabled();
  await page.locator('[data-testid="concept-markdown-input"]').fill("   ");
  await expect(page.locator('[data-testid="concept-save-button"]')).toBeDisabled();
  await createConcept(page, "Saved title", "Saved body");
  const rows = await app.query("SELECT title, markdown FROM concepts");
  expect(rows).toEqual([{ title: "Saved title", markdown: "Saved body" }]);
  await page.reload();
  await expect(page.locator('[data-testid="concept-list"]')).toContainText("Saved title");
});

test("decks remain isolated when selected and refreshed", async ({ page }) => {
  await createDeck(page, "Deck A");
  await createConcept(page, "Only A");
  await createDeck(page, "Deck B");
  await expect(page.locator('[data-testid="concept-item"]')).toHaveCount(0);
  await createConcept(page, "Only B");
  await selectDeck(page, "Deck A");
  await expect(page.locator('[data-testid="concept-list"]')).toContainText("Only A");
  await expect(page.locator('[data-testid="concept-list"]')).not.toContainText("Only B");
  await page.locator('[data-testid="refresh-button"]').click();
  await expect(page.locator('[data-testid="concept-deck-select"] option:checked')).toHaveText("Deck A");
});

test("multi-file picker uses title directives and filenames without a manual markdown note", async ({ page, app }) => {
  await createDeck(page);
  const dialogs = [];
  page.on("dialog", async (dialog) => { dialogs.push(dialog.message()); await dialog.dismiss(); });
  const chooser = page.waitForEvent("filechooser");
  await page.locator('[data-testid="concept-file-button"]').click();
  const picker = await chooser;
  expect(picker.isMultiple()).toBe(true);
  await picker.setFiles([
    noteFile("first.txt", "#+title: ReLU vs sigmoid activation trade-offs\nBody one"),
    noteFile("fallback.md", "Body two"),
    noteFile("unicode.txt", "#+TITLE: 日本語 — α\r\nUnicode body"),
  ]);
  await expect(page.locator('[data-testid="concept-import-status"]')).toContainText("3 of 3");
  await expect(page.locator('[data-testid="concept-item-title"]')).toHaveText([
    "ReLU vs sigmoid activation trade-offs",
    "fallback.md",
    "日本語 — α",
  ]);
  await expect(page.locator('[data-testid="concept-save-button"]')).toBeDisabled();
  expect(dialogs).toEqual([]);
  expect((await app.query("SELECT * FROM concepts")).length).toBe(3);
});

test("explicit import title overrides every note title", async ({ page, app }) => {
  await createDeck(page);
  await page.locator('[data-testid="concept-title-input"]').fill("Explicit title");
  await page.locator('[data-testid="concept-file-input"]').setInputFiles([
    noteFile("a.txt", "#+title: Ignored\nA"), noteFile("b.md", "B"),
  ]);
  await expect(page.locator('[data-testid="concept-import-status"]')).toContainText("2 of 2");
  expect(await app.query("SELECT title FROM concepts")).toEqual([{ title: "Explicit title" }, { title: "Explicit title" }]);
});

test("folder import filters extension case-insensitively and excludes subfolders", async ({ page, app }) => {
  await createDeck(page);
  const folder = path.join(app.runtime, "notes");
  await mkdir(path.join(folder, "nested"), { recursive: true });
  for (const [name, content] of [["one.note", "#+title: One\nA"], ["two.NOTE", "B"], ["skip.md", "C"], ["nested/skip.note", "D"]]) {
    await writeFile(path.join(folder, name), content);
  }
  await page.locator('[data-testid="concept-extension-input"]').fill(".note");
  const chooser = page.waitForEvent("filechooser");
  await page.locator('[data-testid="concept-folder-button"]').click();
  await (await chooser).setFiles(folder);
  await expect(page.locator('[data-testid="concept-import-status"]')).toContainText("2 of 2");
  expect((await app.query("SELECT title FROM concepts ORDER BY title")).map((r) => r.title)).toEqual(["One", "two.NOTE"]);
});

test("empty files are reported while valid notes in the same batch still save", async ({ page, app }) => {
  await createDeck(page);
  await page.locator('[data-testid="concept-file-input"]').setInputFiles([noteFile("empty.txt", " \n"), noteFile("good.md", "Good note")]);
  await expect(page.locator('[data-testid="concept-import-status"]')).toContainText("1 of 2");
  await expect(page.getByRole("alert")).toContainText("empty.txt: The file is empty");
  await expect(page.locator('[data-testid="concept-list"]')).toContainText("good.md");
  expect((await app.query("SELECT * FROM concepts")).length).toBe(1);
});

test("folder input rejects empty extension and reports no matches", async ({ page, app }) => {
  await createDeck(page);
  // The extension field defaults to "org" (most imports here are org-mode notes); clear it to
  // exercise the empty-extension validation path specifically.
  await page.locator('[data-testid="concept-extension-input"]').fill("");
  await page.locator('[data-testid="concept-folder-button"]').click();
  await expect(page.getByRole("alert")).toContainText("Enter a file extension");
  await page.getByRole("button", { name: "Dismiss" }).click();
  const folder = path.join(app.runtime, "notes");
  await mkdir(folder);
  await writeFile(path.join(folder, "skip.txt"), "Not a note");
  // "note", not "org" -- an "org" extension is blocked outright before this check even runs (see
  // the dedicated .org-import-blocked tests), which isn't what this test is checking.
  await page.locator('[data-testid="concept-extension-input"]').fill("note");
  await page.locator('[data-testid="concept-folder-input"]').setInputFiles(folder);
  await expect(page.getByRole("alert")).toContainText("No matching files");
  expect(await app.query("SELECT * FROM concepts")).toEqual([]);
});

test(".org files are blocked from the concept panel, pointing at All Cards instead", async ({ page, app }) => {
  await createDeck(page);
  await page.locator('[data-testid="concept-file-input"]').setInputFiles([
    noteFile("a.org", "#+title: A\nBody"),
    noteFile("b.md", "Body"),
  ]);
  await expect(page.getByRole("alert")).toContainText("All Cards");
  await page.getByRole("button", { name: "Dismiss" }).click();
  expect(await app.query("SELECT * FROM concepts")).toEqual([]);

  const folder = path.join(app.runtime, "notes");
  await mkdir(folder);
  await writeFile(path.join(folder, "c.org"), "#+title: C\nBody");
  const chooser = page.waitForEvent("filechooser");
  await page.locator('[data-testid="concept-folder-button"]').click();
  await (await chooser).setFiles(folder);
  await expect(page.getByRole("alert")).toContainText("All Cards");
  expect(await app.query("SELECT * FROM concepts")).toEqual([]);
});

test("HTML-like titles are displayed literally and cannot execute scripts", async ({ page }) => {
  const title = '<img src=x onerror="window.importXss=true">';
  await createDeck(page, title);
  await createConcept(page, title, "<script>window.importXss=true</script>");
  await expect(page.locator('[data-testid="concept-item-title"]')).toHaveText(title);
  expect(await page.evaluate(() => window.importXss)).toBeUndefined();
  await expect(page.locator('[data-testid="concept-list"] img')).toHaveCount(0);
});

test("import preserves significant Markdown indentation and trailing newlines", async ({ page, app }) => {
  await createDeck(page);
  const markdown = "    indented code\n    second line\n\n";
  await page.locator('[data-testid="concept-file-input"]').setInputFiles(noteFile("code.md", markdown));
  await expect(page.locator('[data-testid="concept-import-status"]')).toContainText("1 of 1");
  expect((await app.query("SELECT markdown FROM concepts"))[0].markdown).toBe(markdown);
});
