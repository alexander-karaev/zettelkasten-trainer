import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ErrorPopup } from "@/components/ErrorPopup";
import { AllConceptsPage } from "@/components/AllConceptsPanel";
import { DeckPanel } from "@/components/DeckPanel";
import { ConceptPanel } from "@/components/ConceptPanel";
import { ReviewPanel } from "@/components/ReviewPanel";
import { ServiceProblemScreen } from "@/components/ServiceProblemScreen";
import { TutorPanel } from "@/components/TutorPanel";
import { useCurrentConceptChat } from "@/hooks/useConceptChat";
import { useDecks } from "@/hooks/useDecks";
import { useMediaQuery } from "@/hooks/useMediaQuery";
import { useOnlineStatus } from "@/hooks/useOnlineStatus";
import { useAutoSync } from "@/hooks/useSync";
import { useAppState } from "@/state/AppStateContext";
import * as api from "@/lib/api";

export default function App() {
  const queryClient = useQueryClient();
  const { data: health, isError } = useQuery({
    queryKey: ["health"],
    queryFn: api.getHealth,
    retry: false,
  });
  const isDesktop = useMediaQuery("(min-width: 1024px)");
  // Checked before anything else renders: an in-progress concept edit locks the
  // whole app to that one task until it's saved or discarded, durable across a full quit/reopen
  // since it's read from the server, not local state that a reload would lose. A fresh draft chat
  // (editing_concept_id null) does not lock anything -- only editing an existing concept does.
  const { data: currentChat } = useCurrentConceptChat();
  const isEditLocked = Boolean(currentChat?.chat?.editing_concept_id);

  // React state (including which deck is selected) doesn't survive a reload, unlike the rest of
  // the app's durable state on the backend. Default to the first deck so a reload -- or simply
  // opening the app fresh -- doesn't strand the user on an empty "no deck selected" screen.
  const { data: decks } = useDecks();
  const { selectedDeckId, setSelectedDeckId, activeTab, setActiveTab } = useAppState();
  const [showAllConcepts, setShowAllConcepts] = useState(false);
  useEffect(() => {
    if (!selectedDeckId && decks && decks.length > 0) {
      setSelectedDeckId(decks[0].deck_id);
    }
  }, [selectedDeckId, decks, setSelectedDeckId]);

  const online = useOnlineStatus();
  // Replays offline ratings and refreshes every deck's offline session.
  const pendingOfflineActionCount = useAutoSync(online);

  // Only while the server itself is reachable: an unreachable server is offline mode, not a
  // service problem. The health query is polled by useOnlineStatus (same key).
  const serviceProblems = online ? (health?.service_problems ?? []) : [];
  const isBlocked = serviceProblems.length > 0;

  const statusLine = !online
    ? "Offline"
    : isError
      ? "Backend needs attention"
      : health
        ? `Backend ready: ${health.model_gateway}`
        : "Checking backend...";
  // Closes the "no UI signal that a sync is pending" gap -- a one-line, best-effort
  // nudge, not a guarantee; a concept can also be pending because Dropbox is briefly unreachable,
  // which resolves itself on the worker's next ~60s cycle with no action needed here. Folded into
  // one "syncing" line with the offline queue's own pending count, since both are
  // the same idea to the user: something is queued, not yet confirmed.
  const pendingSyncCount = (health?.pending_roam_dropbox_sync_count ?? 0) + pendingOfflineActionCount;

  return (
    <div className="mx-auto flex min-h-screen max-w-6xl flex-col gap-4 p-4">
      <ErrorPopup />
      <header className="flex items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold">zettelkasten-trainer</h1>
          <p className="text-sm text-[hsl(var(--muted-foreground))]" data-testid="status-line">
            {statusLine}
          </p>
          {pendingSyncCount > 0 && (
            <p className="text-xs text-[hsl(var(--muted-foreground))]" data-testid="roam-sync-pending-line">
              Syncing {pendingSyncCount} item{pendingSyncCount > 1 ? "s" : ""}…
            </p>
          )}
        </div>
        {!isEditLocked && !isBlocked && (
          <div className="flex items-center gap-2">
            <Button variant="outline" onClick={() => setShowAllConcepts(true)} data-testid="open-all-concepts-button">
              All Cards
            </Button>
            <Button variant="outline" onClick={() => queryClient.invalidateQueries()} data-testid="refresh-button">
              Refresh
            </Button>
          </div>
        )}
      </header>

      {isBlocked ? (
        <ServiceProblemScreen problems={serviceProblems} />
      ) : isEditLocked ? (
        <div className="space-y-2" data-testid="concept-edit-lock-screen">
          <p className="text-sm text-[hsl(var(--muted-foreground))]">
            Finish or discard this edit before doing anything else.
          </p>
          <ConceptPanel />
        </div>
      ) : showAllConcepts ? (
        <AllConceptsPage onClose={() => setShowAllConcepts(false)} />
      ) : activeTab === "review" ? (
        // The Review view, reached only through a deck's Review button (DeckPanel). Leaving it
        // doesn't touch the session: pressing Review again resumes it, exactly like Start did.
        <div className="space-y-4" data-testid="review-view">
          <Button variant="outline" onClick={() => setActiveTab("decks")} data-testid="review-back-button">
            ← Back
          </Button>
          <ReviewPanel />
          <TutorPanel />
        </div>
      ) : isDesktop ? (
        <div className="grid grid-cols-2 gap-4">
          <DeckPanel />
          <ConceptPanel />
        </div>
      ) : (
        <Tabs value={activeTab} onValueChange={setActiveTab}>
          <TabsList className="grid w-full grid-cols-2">
            <TabsTrigger value="decks">Decks</TabsTrigger>
            <TabsTrigger value="concepts">Concepts</TabsTrigger>
          </TabsList>
          <TabsContent value="decks">
            <DeckPanel />
          </TabsContent>
          <TabsContent value="concepts" className="space-y-4">
            <ConceptPanel />
          </TabsContent>
        </Tabs>
      )}
    </div>
  );
}
