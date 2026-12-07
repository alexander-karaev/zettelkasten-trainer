import { readFile } from "node:fs/promises";
import { describe, expect, test } from "vitest";

// The other checks from the old vanilla-JS app's static.test.mjs (that app.js never calls
// fetch() directly, that specific error-handling strings appear in the source, etc.) don't apply
// to a bundled TS/React app: "never calls fetch outside the transport layer" is enforced by
// scripts/check-egress.mjs against the built bundle instead, and the rest were source-text
// regexes against imperative DOM code that no longer exists in this form. The corresponding
// user-facing behavior is covered by the Playwright e2e suite against the real rendered app.
describe("index.html", () => {
  test("loads the self-hosted katex stylesheet (no third-party CDN)", async () => {
    const html = await readFile(new URL("../index.html", import.meta.url), "utf8");
    expect(html).toMatch(/vendor\/katex\/katex\.min\.css/);
  });
});
