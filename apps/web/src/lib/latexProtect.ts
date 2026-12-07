// Shared between markdown.ts and org.ts: both convert a lightweight markup language to HTML, and
// both need LaTeX spans left untouched by that conversion for useRenderLatex to render afterward.

// Mirrors KaTeX's own delimiter list (useRenderLatex.ts) -- longest/most specific first so `$$...$$`
// isn't half-matched by the single-`$` pattern.
const LATEX_PATTERNS: RegExp[] = [
  /\$\$[\s\S]+?\$\$/g,
  /\\\[[\s\S]+?\\\]/g,
  /\\\([\s\S]+?\\\)/g,
  /\$(?!\$)[^\n$]+?\$/g,
];

const PLACEHOLDER_PREFIX = "\u0000LATEX";
const PLACEHOLDER_SUFFIX = "\u0000";

export function escapeHtml(text: string): string {
  return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

// The markup language's own emphasis/underscore handling would otherwise mangle LaTeX source (e.g.
// `$a_b$`'s underscore, or `$2*3$`'s asterisk) before KaTeX ever sees it. Swapping each math span
// for an opaque placeholder before that conversion runs, then splicing the original (HTML-escaped)
// source back into the rendered HTML, keeps LaTeX untouched while prose around it still formats.
export function protectLatex(text: string): { text: string; spans: string[] } {
  const spans: string[] = [];
  let protectedText = text;
  for (const pattern of LATEX_PATTERNS) {
    protectedText = protectedText.replace(pattern, (match) => {
      const index = spans.length;
      spans.push(match);
      return `${PLACEHOLDER_PREFIX}${index}${PLACEHOLDER_SUFFIX}`;
    });
  }
  return { text: protectedText, spans };
}

export function restoreLatex(html: string, spans: string[]): string {
  const placeholderPattern = new RegExp(`${PLACEHOLDER_PREFIX}(\\d+)${PLACEHOLDER_SUFFIX}`, "g");
  return html.replace(placeholderPattern, (_match, index: string) => escapeHtml(spans[Number(index)] ?? ""));
}
