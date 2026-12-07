import { readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { test, expect } from "./fixtures.js";

test.use({ copyWebRoot: true });

// The app's service worker serves its own cached copy of the app (so it can open offline). After a
// deploy, the new worker must take over on the next reload -- not only once every tab is closed,
// which is what used to happen (vite.config.ts's skipWaiting/clientsClaim).
test("a new deploy shows up after a reload, without closing the tab", async ({ page, app }) => {
  await page.waitForFunction(() => navigator.serviceWorker?.controller !== null, null, { timeout: 20_000 });
  await expect(page.locator('meta[name="build"]')).toHaveCount(0);

  // "Deploy" a new build: changed index.html, and the new revision for it in the worker's precache
  // list, which is what makes the browser see a new service worker.
  const indexPath = path.join(app.webRoot, "index.html");
  await writeFile(indexPath, (await readFile(indexPath, "utf8")).replace("<title>", '<meta name="build" content="v2"><title>'));
  const swPath = path.join(app.webRoot, "sw.js");
  const sw = await readFile(swPath, "utf8");
  const updated = sw.replace(/\{url:"index\.html",revision:"[0-9a-f]+"\}/, '{url:"index.html",revision:"0000000000000000000000000000beef"}');
  expect(updated).not.toBe(sw);
  await writeFile(swPath, updated);

  await page.reload();
  // The reload itself is still served by the old worker; the new one installs, takes over and
  // reloads the page once more on its own.
  await expect(page.locator('meta[name="build"]')).toHaveAttribute("content", "v2", { timeout: 30_000 });
  await expect(page.locator('[data-testid="status-line"]')).toContainText("Backend ready");
});
