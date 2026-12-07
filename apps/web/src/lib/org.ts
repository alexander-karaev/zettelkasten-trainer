import DOMPurify from "dompurify";
import { escapeHtml, protectLatex, restoreLatex } from "./latexProtect";

// A deliberately small subset of org-mode syntax -- enough to render a roam node's body legibly in
// the Roam Viewer, not a faithful reimplementation of Emacs's own exporter. Property drawers and
// the #+title: line are stripped (the viewer shows the title separately); headlines, *bold*,
// /italic/, ~code~/=code=, and [[id:...][description]] links (resolved to in-viewer navigation via
// a data-roam-node-id attribute the viewer's own click handler reads) are supported.

const ALLOWED_TAGS = ["p", "br", "strong", "em", "code", "h1", "h2", "h3", "h4", "h5", "h6", "a"];
const ALLOWED_ATTR = ["href", "data-roam-node-id"];

function stripDrawersAndTitle(text: string): string {
  return text
    .replace(/^[\t ]*:PROPERTIES:[\s\S]*?^[\t ]*:END:[\t ]*$/gim, "")
    .replace(/^[\t ]*#\+title:.*$/gim, "");
}

// Inline transforms run on already-escaped text, so matched delimiter characters (*, /, ~, =, [, ])
// are never HTML-meaningful -- only the real angle brackets/ampersands/quotes were escaped.
//
// A single alternated regex, rather than chained sequential .replace() calls, is deliberate: each
// match consumes text moving forward, so a tag emitted for one match (e.g. the "/" inside a link's
// </a>) can never be re-scanned and mismatched by a later pass's pattern (which previously garbled
// links that happened to land near an unrelated "/" elsewhere on the same line).
const INLINE_PATTERN = /\[\[id:([^\]]+)\](?:\[([^\]]*)\])?\]|\*(\S[^*\n]*?)\*|\/(\S[^/\n]*?)\/|~(\S[^~\n]*?)~|=(\S[^=\n]*?)=/g;

function renderInline(escapedLine: string): string {
  return escapedLine.replace(
    INLINE_PATTERN,
    (_match, linkId?: string, linkLabel?: string, bold?: string, italic?: string, code1?: string, code2?: string) => {
      if (linkId !== undefined) return `<a href="#" data-roam-node-id="${linkId}">${linkLabel || linkId}</a>`;
      if (bold !== undefined) return `<strong>${bold}</strong>`;
      if (italic !== undefined) return `<em>${italic}</em>`;
      const code = code1 !== undefined ? code1 : code2;
      return `<code>${code}</code>`;
    },
  );
}

function renderBody(text: string): string {
  const lines = text.split("\n");
  const blocks: string[] = [];
  let paragraph: string[] = [];

  function flushParagraph() {
    if (paragraph.length === 0) return;
    blocks.push(`<p>${paragraph.map((line) => renderInline(escapeHtml(line))).join("<br>")}</p>`);
    paragraph = [];
  }

  for (const line of lines) {
    const headline = line.match(/^(\*+)\s+(.*)$/);
    if (headline) {
      flushParagraph();
      const level = Math.min(headline[1].length, 6);
      blocks.push(`<h${level}>${renderInline(escapeHtml(headline[2]))}</h${level}>`);
    } else if (line.trim() === "") {
      flushParagraph();
    } else {
      paragraph.push(line);
    }
  }
  flushParagraph();
  return blocks.join("\n");
}

// Converts org-mode body text to sanitized HTML, leaving LaTeX spans as raw text for useRenderLatex
// to render afterward on the resulting DOM. Clicking a resolved [[id:...]] link is handled by the
// Roam Viewer itself (a data-roam-node-id attribute, not a real navigable href).
export function renderOrgToSafeHtml(text: string): string {
  const { text: protectedText, spans } = protectLatex(stripDrawersAndTitle(text));
  const rawHtml = renderBody(protectedText);
  const restoredHtml = restoreLatex(rawHtml, spans);
  return DOMPurify.sanitize(restoredHtml, { ALLOWED_TAGS, ALLOWED_ATTR });
}
