import * as React from "react";

interface FeedbackContextValue {
  message: string;
  setFeedback: (text: string) => void;
  // Shown on the home screen (Decks panel), e.g. after Finish Session sends the user back there.
  homeNotice: string;
  setHomeNotice: (text: string) => void;
  // The session Finish Session just closed, while the home screen follows its background grading.
  gradingSessionId: string | null;
  setGradingSessionId: (sessionId: string | null) => void;
}

const FeedbackContext = React.createContext<FeedbackContextValue | null>(null);

export function FeedbackProvider({ children }: { children: React.ReactNode }) {
  const [message, setFeedback] = React.useState("");
  const [homeNotice, setHomeNotice] = React.useState("");
  const [gradingSessionId, setGradingSessionId] = React.useState<string | null>(null);
  const value = React.useMemo(
    () => ({ message, setFeedback, homeNotice, setHomeNotice, gradingSessionId, setGradingSessionId }),
    [message, homeNotice, gradingSessionId],
  );
  return <FeedbackContext.Provider value={value}>{children}</FeedbackContext.Provider>;
}

export function useFeedback(): FeedbackContextValue {
  const ctx = React.useContext(FeedbackContext);
  if (!ctx) throw new Error("useFeedback must be used within FeedbackProvider");
  return ctx;
}
