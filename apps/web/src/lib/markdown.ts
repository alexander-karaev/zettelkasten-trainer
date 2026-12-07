import { marked } from "marked";
import DOMPurify from "dompurify";
import { protectLatex, restoreLatex } from "./latexProtect";

marked.setOptions({ breaks: true, gfm: true });

const ALLOWED_TAGS = [
  "p", "br", "strong", "em", "del", "code", "pre", "blockquote",
  "ul", "ol", "li", "h1", "h2", "h3", "h4", "h5", "h6",
  "a", "table", "thead", "tbody", "tr", "th", "td", "hr",
];

// Converts markdown to sanitized HTML, leaving any LaTeX spans (KaTeX's own delimiters) as raw
// text for useRenderLatex to render afterward on the resulting DOM.
export function renderMarkdownToSafeHtml(text: string): string {
  const { text: protectedText, spans } = protectLatex(text);
  const rawHtml = marked.parse(protectedText) as string;
  const restoredHtml = restoreLatex(rawHtml, spans);
  return DOMPurify.sanitize(restoredHtml, { ALLOWED_TAGS, ALLOWED_ATTR: ["href"] });
}
