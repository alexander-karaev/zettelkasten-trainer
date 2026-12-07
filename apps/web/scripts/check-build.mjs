import { access, readdir, readFile } from "node:fs/promises";

const distRoot = new URL("../dist/", import.meta.url);

async function requireExists(path) {
  await access(new URL(path, distRoot));
}

await requireExists("index.html");
await requireExists("vendor/katex/katex.min.css");

const html = await readFile(new URL("index.html", distRoot), "utf8");
if (!/<script[^>]*type="module"[^>]*src="[^"]+\.js"/.test(html)) {
  throw new Error("dist/index.html does not reference a built module script");
}

const assets = await readdir(new URL("assets/", distRoot));
if (!assets.some((name) => name.endsWith(".js"))) {
  throw new Error("dist/assets contains no built JavaScript bundle");
}
if (!assets.some((name) => name.endsWith(".css"))) {
  throw new Error("dist/assets contains no built stylesheet");
}

console.log("Build output check passed");
