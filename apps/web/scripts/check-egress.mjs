import { readdir, readFile, access } from "node:fs/promises";
import { join } from "node:path";

// Two-part policy, split because bundling changes what's checkable at each stage:
//
// 1. Source-level (pre-bundle): only trainerTransport.ts may call the raw network APIs at all.
//    This is the original "one transport module owns the network" architectural rule, checked
//    where file identity is still meaningful -- post-bundle, Vite may merge everything into one
//    chunk, so a per-file exemption stops being checkable there.
// 2. Dist-level (post-bundle, after `npm run build`): no hardcoded absolute http(s) URL may exist
//    anywhere in the shipped bundle. This is the check that actually matters for "the browser
//    only talks to its own origin" (ARCHITECTURE.md SS18.2) and is *more* valuable now than in the
//    old zero-dependency app, since real npm dependencies could smuggle in a telemetry/CDN call
//    that source review alone wouldn't catch.

const root = new URL("..", import.meta.url);
const srcRoot = new URL("../src/", import.meta.url);
const distRoot = new URL("../dist/", import.meta.url);

const NETWORK_TOKENS = ["fetch(", "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon"];
const URL_TOKENS = ["http://", "https://"];
const SOURCE_EXEMPT = new Set(["trainerTransport.ts"]);

// Known-benign URL-shaped strings baked into React/KaTeX/marked themselves: XML namespace URIs
// are DOM API constants (document.createElementNS, never fetched), React's error-decoder link is
// text shown inside a thrown Error message for a developer to read (never auto-requested), and
// marked's `"http://"+` is how it prefixes a bare "www.foo.com" autolink's href attribute when
// rendering markdown -- a string literal used to build an anchor tag, never fetched by the app
// itself. Excluded by exact substring rather than dropping the check, so a real hardcoded call is
// still caught.
const KNOWN_BENIGN_DIST_PATTERNS = [
  "http://www.w3.org/",
  "https://reactjs.org/docs/error-decoder.html",
  '"http://"+',
  // A license/attribution comment banner emitted verbatim by Babel's regenerator-runtime helper
  // (pulled in transitively now that a real dependency needs it) -- text, not a network call.
  "https://github.com/babel/babel/blob/main/packages/babel-helpers/LICENSE",
  // marked's own internal "report this bug" text inside a thrown Error's message, same category
  // as React's error-decoder link above -- read by a developer, never auto-requested.
  "https://github.com/markedjs/marked.",
  // Workbox's (vite-plugin-pwa's service-worker runtime) own console.warn text
  // when precaching a URL with no revision info -- a developer-facing diagnostic link inside a
  // string concatenated into console.warn(), same category as the others above: never fetched.
  "https://bit.ly/wb-precache",
];

function stripKnownBenign(source) {
  let stripped = source;
  for (const pattern of KNOWN_BENIGN_DIST_PATTERNS) {
    stripped = stripped.split(pattern).join("");
  }
  return stripped;
}

async function collectFiles(dirUrl, extensions, skipDirNames = new Set()) {
  let entries;
  try {
    entries = await readdir(dirUrl, { withFileTypes: true });
  } catch (err) {
    if (err.code === "ENOENT") return [];
    throw err;
  }
  const out = [];
  for (const entry of entries) {
    if (entry.isDirectory() && skipDirNames.has(entry.name)) continue;
    const childUrl = new URL(entry.name + (entry.isDirectory() ? "/" : ""), dirUrl);
    if (entry.isDirectory()) {
      out.push(...(await collectFiles(childUrl, extensions, skipDirNames)));
    } else if (extensions.some((ext) => entry.name.endsWith(ext))) {
      out.push(childUrl);
    }
  }
  return out;
}

const violations = [];

for (const fileUrl of await collectFiles(srcRoot, [".ts", ".tsx"])) {
  const name = fileUrl.pathname.split("/").pop();
  if (name.endsWith(".test.ts") || name.endsWith(".test.tsx")) continue;
  const source = await readFile(fileUrl, "utf8");
  const tokens = SOURCE_EXEMPT.has(name) ? URL_TOKENS : [...NETWORK_TOKENS, ...URL_TOKENS];
  for (const token of tokens) {
    if (source.includes(token)) violations.push(`${fileUrl.pathname}: ${token}`);
  }
}

const htmlSource = await readFile(new URL("../index.html", import.meta.url), "utf8");
for (const token of URL_TOKENS) {
  if (htmlSource.includes(token)) violations.push(`index.html: ${token}`);
}

let distExists = true;
try {
  await access(distRoot);
} catch {
  distExists = false;
}
if (distExists) {
  // vendor/ is pre-vetted third-party static assets (KaTeX), copied verbatim from public/ --
  // out of scope for scanning our own app code and dependency bundle, same as the old policy's
  // implicit scope (it only ever scanned src/, never vendor/).
  for (const fileUrl of await collectFiles(distRoot, [".js", ".html"], new Set(["vendor"]))) {
    const source = stripKnownBenign(await readFile(fileUrl, "utf8"));
    for (const token of URL_TOKENS) {
      if (source.includes(token)) violations.push(`${fileUrl.pathname}: ${token}`);
    }
  }
} else {
  console.warn("dist/ not found -- skipping built-bundle egress scan (run `npm run build` first for full coverage).");
}

if (violations.length) {
  console.error("Egress policy violations found:\n" + violations.join("\n"));
  process.exit(1);
}
console.log("Egress check passed" + (distExists ? " (source + dist)" : " (source only)"));
