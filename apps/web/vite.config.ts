import { fileURLToPath, URL } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { VitePWA } from "vite-plugin-pwa";

// In dev, Vite serves the app on its own port and proxies API/SSE calls to the Python backend
// (started separately, default http://127.0.0.1:8000). In production the Python server serves
// the built `dist/` output directly from the same origin, so no proxy is needed there.
export default defineConfig({
  plugins: [
    react(),
    tailwindcss(),
    // Offline support needs the SPA itself to boot with zero network requests
    // succeeding, not just its data -- the precached app shell is what makes that possible.
    // registerType: "autoUpdate" rather than prompting, matching this app's low-friction,
    // single-user posture elsewhere; injectRegister: false since registration is explicit in
    // main.tsx instead, so it's visible there rather than injected invisibly into index.html.
    // No webmanifest icons are declared (none exist in this repo) -- "Add to Home Screen"
    // installability needs them, offline precaching does not.
    VitePWA({
      registerType: "autoUpdate",
      injectRegister: false,
      manifest: {
        name: "zettelkasten-trainer",
        short_name: "zettelkasten-trainer",
        start_url: "/",
        display: "standalone",
      },
      workbox: {
        // A new build's service worker takes over as soon as it has installed, instead of waiting
        // until every tab of the app is closed (registerType alone doesn't set these here: the
        // generated sw.js only skipped waiting on a message nothing ever sent). registerSW in
        // main.tsx then reloads the page once, so a deploy shows up on the next open or reload.
        skipWaiting: true,
        clientsClaim: true,
        // mjs: useRenderLatex.ts loads public/vendor/katex/contrib/auto-render.mjs as a genuine
        // runtime ESM import (deliberately outside Vite's bundle, see that file) on every
        // markdown render -- i.e. almost everywhere in the app. Without it in the precache,
        // offline mode breaks on first render under a real network cutoff, not just a
        // cosmetic missing-math-formatting gap.
        globPatterns: ["**/*.{js,mjs,css,html,svg,woff,woff2}"],
      },
    }),
  ],
  resolve: {
    alias: {
      "@": fileURLToPath(new URL("./src", import.meta.url)),
    },
  },
  server: {
    proxy: {
      "/api": {
        target: process.env.TRAINER_API_ORIGIN || "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
});
