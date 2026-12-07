import * as React from "react";

interface AppStateValue {
  selectedDeckId: string | null;
  setSelectedDeckId: (deckId: string | null) => void;
  sessionId: string | null;
  setSessionId: (sessionId: string | null) => void;
  // Mirrors selectedDeckId but as a ref, so a late-resolving async response (e.g. a delayed
  // start-session call) can check "is this still the deck the user has selected?" against the
  // current value at resolution time, not a stale value captured in its own closure when it was
  // first fired.
  selectedDeckIdRef: React.MutableRefObject<string | null>;
  // Which view is showing: "review" is the Review view (Review + Active Questions panels, reached
  // only through a deck's Review button); "decks"/"concepts" are the home view, where the value
  // also picks the mobile tab. Lifted here so panels can navigate.
  activeTab: string;
  setActiveTab: (tab: string) => void;
  // A deck's Review button: selects the deck, opens the Review view and asks ReviewPanel to start
  // (or resume) that deck's session -- exactly what the old Start button did.
  openReview: (deckId: string) => void;
  // Bumped by openReview. ReviewPanel calls takeReviewRequest() when it changes, which is true
  // once per press -- so remounting the Review view (e.g. after All Cards) never starts again.
  reviewRequest: number;
  takeReviewRequest: () => boolean;
}

const AppStateContext = React.createContext<AppStateValue | null>(null);

export function AppStateProvider({ children }: { children: React.ReactNode }) {
  const [selectedDeckId, setSelectedDeckIdState] = React.useState<string | null>(null);
  const [sessionId, setSessionId] = React.useState<string | null>(null);
  const [activeTab, setActiveTab] = React.useState("decks");
  const [reviewRequest, setReviewRequest] = React.useState(0);
  const selectedDeckIdRef = React.useRef<string | null>(null);
  const handledReviewRequestRef = React.useRef(0);

  // Switching decks invalidates whatever session was open for the previous deck.
  const setSelectedDeckId = React.useCallback((deckId: string | null) => {
    selectedDeckIdRef.current = deckId;
    setSelectedDeckIdState(deckId);
    setSessionId(null);
  }, []);

  const openReview = React.useCallback(
    (deckId: string) => {
      setSelectedDeckId(deckId);
      setActiveTab("review");
      setReviewRequest((n) => n + 1);
    },
    [setSelectedDeckId],
  );

  const takeReviewRequest = React.useCallback(() => {
    if (handledReviewRequestRef.current === reviewRequest) return false;
    handledReviewRequestRef.current = reviewRequest;
    return true;
  }, [reviewRequest]);

  const value = React.useMemo(
    () => ({
      selectedDeckId,
      setSelectedDeckId,
      sessionId,
      setSessionId,
      selectedDeckIdRef,
      activeTab,
      setActiveTab,
      openReview,
      reviewRequest,
      takeReviewRequest,
    }),
    [selectedDeckId, setSelectedDeckId, sessionId, activeTab, openReview, reviewRequest, takeReviewRequest],
  );
  return <AppStateContext.Provider value={value}>{children}</AppStateContext.Provider>;
}

export function useAppState(): AppStateValue {
  const ctx = React.useContext(AppStateContext);
  if (!ctx) throw new Error("useAppState must be used within AppStateProvider");
  return ctx;
}
