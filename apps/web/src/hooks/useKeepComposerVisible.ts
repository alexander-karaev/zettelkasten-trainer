import { type RefObject, useEffect } from "react";

// On a phone the on-screen keyboard takes up the lower half of the screen, and a message box near
// the bottom of the page ends up behind it. Whenever the visible area shrinks or grows (the
// keyboard opening or closing) while the message box has focus, scroll the box -- with its
// buttons -- back into view.
export function useKeepComposerVisible(composerRef: RefObject<HTMLElement>) {
  useEffect(() => {
    const keepVisible = () => {
      const composer = composerRef.current;
      if (composer && composer.contains(document.activeElement)) composer.scrollIntoView({ block: "nearest" });
    };
    const viewport = window.visualViewport;
    viewport?.addEventListener("resize", keepVisible);
    window.addEventListener("resize", keepVisible);
    return () => {
      viewport?.removeEventListener("resize", keepVisible);
      window.removeEventListener("resize", keepVisible);
    };
  }, [composerRef]);
}
