import { forwardRef, useMemo } from "react";
import { renderMarkdownToSafeHtml } from "@/lib/markdown";

type MarkdownProps = {
  text: string;
  className?: string;
  "data-testid"?: string;
};

// A ref-forwarding div so callers can still attach useRenderLatex's ref directly -- KaTeX's
// auto-render runs on this element after React commits the markdown-rendered HTML into it.
export const Markdown = forwardRef<HTMLDivElement, MarkdownProps>(function Markdown(
  { text, className, "data-testid": dataTestId },
  ref,
) {
  const html = useMemo(() => renderMarkdownToSafeHtml(text), [text]);
  return (
    <div ref={ref} className={className} data-testid={dataTestId} dangerouslySetInnerHTML={{ __html: html }} />
  );
});
