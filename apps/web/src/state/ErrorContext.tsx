import * as React from "react";

interface ErrorContextValue {
  message: string | null;
  showError: (error: unknown) => void;
  dismiss: () => void;
}

const ErrorContext = React.createContext<ErrorContextValue | null>(null);

export function ErrorProvider({ children }: { children: React.ReactNode }) {
  const [message, setMessage] = React.useState<string | null>(null);
  const showError = React.useCallback((error: unknown) => {
    const text = error instanceof Error ? error.message : String(error);
    setMessage(text);
  }, []);
  const dismiss = React.useCallback(() => setMessage(null), []);
  const value = React.useMemo(() => ({ message, showError, dismiss }), [message, showError, dismiss]);
  return <ErrorContext.Provider value={value}>{children}</ErrorContext.Provider>;
}

export function useErrorHandler(): ErrorContextValue {
  const ctx = React.useContext(ErrorContext);
  if (!ctx) throw new Error("useErrorHandler must be used within ErrorProvider");
  return ctx;
}
