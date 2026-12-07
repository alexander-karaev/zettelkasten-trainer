import { useEffect, useRef } from "react";

// KaTeX stays self-hosted (public/vendor/katex, copied verbatim from the previous vanilla-JS
// app) rather than the npm react-katex package or a CDN -- matches the CSP's script-src 'self'
// and the no-third-party-CDN egress policy. Loaded as a real same-origin ESM module at runtime
// (works identically in dev and in the built dist/, since Vite copies public/ files verbatim),
// deliberately left out of Vite's static bundle analysis since it's a plain static asset, not a
// source module.
type RenderMathInElement = (element: HTMLElement, options: Record<string, unknown>) => void;

let rendererPromise: Promise<RenderMathInElement> | null = null;

function loadRenderer(): Promise<RenderMathInElement> {
  if (!rendererPromise) {
    // Built from a variable, not an inline literal, so Rollup's dynamic-import analysis leaves
    // this as a genuine runtime import instead of trying to statically resolve/bundle a path
    // that only exists as a public/ asset, not a source module.
    const rendererPath = "/vendor/katex/contrib/auto-render.mjs";
    rendererPromise = import(/* @vite-ignore */ rendererPath).then((mod) => mod.default as RenderMathInElement);
  }
  return rendererPromise;
}

const KATEX_OPTIONS = {
  delimiters: [
    { left: "$$", right: "$$", display: true },
    { left: "\\[", right: "\\]", display: true },
    { left: "\\(", right: "\\)", display: false },
    { left: "$", right: "$", display: false },
  ],
  throwOnError: false,
};

// Attach the returned ref to any element whose text content may contain LaTeX; re-renders
// whenever a value in `deps` changes (typically the text being displayed).
export function useRenderLatex<T extends HTMLElement>(deps: unknown[]) {
  const ref = useRef<T>(null);
  useEffect(() => {
    let cancelled = false;
    loadRenderer().then((renderMathInElement) => {
      if (cancelled || !ref.current) return;
      try {
        renderMathInElement(ref.current, KATEX_OPTIONS);
      } catch (err) {
        console.warn("LaTeX rendering warning:", err);
      }
    });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return ref;
}
