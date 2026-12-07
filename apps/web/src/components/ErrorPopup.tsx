import { Button } from "@/components/ui/button";
import { useErrorHandler } from "@/state/ErrorContext";

export function ErrorPopup() {
  const { message, dismiss } = useErrorHandler();
  if (!message) return null;
  return (
    <div
      role="alert"
      aria-live="assertive"
      data-testid="error-popup"
      className="fixed inset-x-4 top-4 z-50 mx-auto flex max-w-md items-start justify-between gap-3 rounded-lg border border-[hsl(var(--destructive))] bg-[hsl(var(--card))] p-4 shadow-lg sm:inset-x-auto sm:right-4"
    >
      <div>
        <strong className="block text-sm font-semibold text-[hsl(var(--destructive))]">Error</strong>
        <div data-testid="error-popup-message" className="mt-1 text-sm">
          {message}
        </div>
      </div>
      <Button variant="outline" size="sm" onClick={dismiss} data-testid="error-dismiss-button">
        Dismiss
      </Button>
    </div>
  );
}
