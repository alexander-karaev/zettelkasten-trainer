import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { useCreateDeck, useDecks, useDeleteDeck } from "@/hooks/useDecks";
import { useOnlineStatus } from "@/hooks/useOnlineStatus";
import { useSyncRunner } from "@/hooks/useSync";
import { useAppState } from "@/state/AppStateContext";
import { useFeedback } from "@/state/FeedbackContext";
import * as offlineStore from "@/lib/offlineStore";
import type { OfflineSession } from "@/lib/offlineStore";
import { OFFLINE_SESSIONS_CHANGED, remainingInSession } from "@/lib/offlineSync";
import * as api from "@/lib/api";
import type { SessionGrading } from "@/lib/types";

const GRADING_POLL_MS = 3000;

function concepts(n: number) {
  return `${n} concept${n === 1 ? "" : "s"}`;
}

// What became of a finished session's background grading, once nothing is left pending.
function gradingResultNotice({ graded, ungraded }: SessionGrading) {
  const parts = ["Session finished."];
  if (graded > 0) parts.push(`Graded ${concepts(graded)} from your chat.`);
  if (ungraded > 0) {
    parts.push(`${concepts(ungraded)} couldn't be graded (answer too short) and ${ungraded === 1 ? "is" : "are"} due again.`);
  }
  return parts.join(" ");
}

// The notice Finish Session leaves on the home screen. While the finished session's chats are
// being graded in the background it polls that session, then reports how many were graded and
// how many were too thin to grade -- those are due again, so the due counts are refreshed too.
function HomeNotice() {
  const { homeNotice, gradingSessionId } = useFeedback();
  const queryClient = useQueryClient();
  const { data: grading } = useQuery({
    queryKey: ["session-grading", gradingSessionId],
    queryFn: () => api.getSession(gradingSessionId as string).then((res) => res.session.grading),
    enabled: Boolean(gradingSessionId),
    refetchInterval: (query) => ((query.state.data?.pending ?? 1) > 0 ? GRADING_POLL_MS : false),
  });
  const done = Boolean(gradingSessionId && grading && grading.pending === 0);
  useEffect(() => {
    if (done) queryClient.invalidateQueries({ queryKey: ["decks"] });
  }, [done, queryClient]);
  const text = done && grading ? gradingResultNotice(grading) : homeNotice;
  if (!text) return null;
  return (
    <p className="text-sm text-[hsl(var(--muted-foreground))]" data-testid="home-notice">
      {text}
    </p>
  );
}
import { formatRelativeTime } from "@/lib/format";
import type { Deck } from "@/lib/types";

const LONG_PRESS_MS = 550;
// Only to keep the relative "Last synced" label roughly current; the sessions themselves are
// re-read whenever a sync or an offline review changes them (OFFLINE_SESSIONS_CHANGED).
const LAST_SYNCED_TICK_MS = 30000;

// Every deck's offline session as of the last Sync, keyed by deck_id.
function useOfflineSessions(): Record<string, OfflineSession> {
  const [sessions, setSessions] = useState<Record<string, OfflineSession>>({});
  useEffect(() => {
    let cancelled = false;
    function refresh() {
      offlineStore
        .getAllOfflineSessions()
        .then((all) => {
          if (cancelled) return;
          setSessions(Object.fromEntries(all.map((session) => [session.deck_id, session])));
        })
        .catch(() => {});
    }
    refresh();
    window.addEventListener(OFFLINE_SESSIONS_CHANGED, refresh);
    const interval = setInterval(refresh, LAST_SYNCED_TICK_MS);
    return () => {
      cancelled = true;
      window.removeEventListener(OFFLINE_SESSIONS_CHANGED, refresh);
      clearInterval(interval);
    };
  }, []);
  return sessions;
}

export function DeckPanel() {
  const { data: decks = [], isLoading } = useDecks();
  const { selectedDeckId, setSelectedDeckId, openReview } = useAppState();
  const createDeck = useCreateDeck();
  const deleteDeck = useDeleteDeck();
  const online = useOnlineStatus();
  const sync = useSyncRunner();
  const offlineSessions = useOfflineSessions();
  const lastSyncedAt = Object.values(offlineSessions)[0]?.synced_at ?? null;
  const [title, setTitle] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<Deck | null>(null);
  const [confirmText, setConfirmText] = useState("");
  const longPressTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  function cancelLongPress() {
    if (longPressTimer.current !== null) {
      clearTimeout(longPressTimer.current);
      longPressTimer.current = null;
    }
  }

  function startLongPress(deck: Deck) {
    cancelLongPress();
    longPressTimer.current = setTimeout(() => {
      longPressTimer.current = null;
      setDeleteTarget(deck);
      setConfirmText("");
    }, LONG_PRESS_MS);
  }

  function closeDeleteDialog() {
    setDeleteTarget(null);
    setConfirmText("");
  }

  const confirmMatches = confirmText.trim().toLowerCase() === "delete";

  return (
    <Card>
      <CardHeader>
        <CardTitle>
          Decks{" "}
          <span className="text-sm font-normal text-[hsl(var(--muted-foreground))]" data-testid="deck-count">
            {decks.length}
          </span>
        </CardTitle>
        {/* Replays anything reviewed offline, then downloads every deck's open session (opening one
            wherever cards are due) so any of them can be reviewed offline. Also
            runs on its own in the background (useAutoSync); this is for doing it right now. */}
        <div className="flex items-center gap-2">
          {lastSyncedAt && (
            <span className="text-xs text-[hsl(var(--muted-foreground))]" data-testid="last-synced">
              Synced {formatRelativeTime(lastSyncedAt)}
            </span>
          )}
          <Button
            variant="outline"
            size="sm"
            disabled={!online || sync.isSyncing}
            title={online ? undefined : "Reconnect to sync"}
            onClick={() => sync.run({ quiet: false })}
            data-testid="sync-button"
          >
            {sync.isSyncing ? "Syncing…" : "Sync"}
          </Button>
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        <HomeNotice />
        <form
          className="flex gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            const trimmed = title.trim();
            if (!trimmed) return;
            createDeck.mutate(trimmed, {
              onSuccess: (deck) => {
                setTitle("");
                setSelectedDeckId(deck.deck_id);
              },
            });
          }}
        >
          <Input
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            placeholder="Deck title"
            autoComplete="off"
            data-testid="deck-title-input"
          />
          <Button type="submit" data-testid="deck-create-button">
            Create
          </Button>
        </form>
        <div className="space-y-2" data-testid="deck-list">
          {isLoading && <p className="text-sm text-[hsl(var(--muted-foreground))]">Loading decks…</p>}
          {decks.map((deck) => {
            const offlineSession = offlineSessions[deck.deck_id];
            // Offline, the server's count is stale the moment you rate something, so count what's
            // left in this device's copy of the session instead.
            const dueCount = online ? deck.due_count : offlineSession ? remainingInSession(offlineSession) : 0;
            // Offline review needs a session downloaded by Sync; the device never creates one.
            const reviewable = online || Boolean(offlineSession?.session_id);
            return (
              <div
                key={deck.deck_id}
                className="flex items-center justify-between gap-2 rounded-md border border-[hsl(var(--border))] p-3 select-none"
                data-testid="deck-list-item"
                data-selected={deck.deck_id === selectedDeckId ? "true" : "false"}
                onPointerDown={() => startLongPress(deck)}
                onPointerUp={cancelLongPress}
                onPointerLeave={cancelLongPress}
                onPointerCancel={cancelLongPress}
                onContextMenu={(event) => event.preventDefault()}
                title="Press and hold to delete this deck"
              >
                <div className="min-w-0">
                  <div className="truncate font-medium" data-testid="deck-item-title">
                    {deck.title}
                  </div>
                  {/* Red when anything is outstanding, so what still needs reviewing stands out the
                      moment the app opens. */}
                  {dueCount > 0 ? (
                    <div className="text-xs font-medium text-[hsl(var(--destructive))]" data-testid="deck-due-count">
                      {dueCount} due
                    </div>
                  ) : (
                    <div className="text-xs text-[hsl(var(--muted-foreground))]" data-testid="deck-due-count">
                      Nothing due
                    </div>
                  )}
                </div>
                <div className="flex flex-shrink-0 gap-2">
                  <Button
                    variant={deck.deck_id === selectedDeckId ? "default" : "secondary"}
                    size="sm"
                    disabled={!reviewable}
                    title={reviewable ? undefined : "Not synced for offline review -- reconnect and Sync first"}
                    onPointerDown={(event) => event.stopPropagation()}
                    onClick={() => openReview(deck.deck_id)}
                    data-testid="deck-review-button"
                  >
                    Review
                  </Button>
                </div>
              </div>
            );
          })}
        </div>
      </CardContent>

      {deleteTarget && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
          data-testid="deck-delete-dialog"
          onClick={closeDeleteDialog}
        >
          <Card className="w-full max-w-sm" onClick={(event) => event.stopPropagation()}>
            <CardHeader>
              <CardTitle>Delete deck forever?</CardTitle>
            </CardHeader>
            <CardContent className="space-y-3">
              <p className="text-sm text-[hsl(var(--muted-foreground))]">
                This permanently deletes <strong>{deleteTarget.title}</strong> and cannot be undone. Type{" "}
                <strong>delete</strong> below to confirm.
              </p>
              <Input
                autoFocus
                value={confirmText}
                onChange={(event) => setConfirmText(event.target.value)}
                placeholder="Type delete to confirm"
                autoComplete="off"
                data-testid="deck-delete-confirm-input"
              />
              <div className="flex justify-end gap-2">
                <Button variant="outline" onClick={closeDeleteDialog} data-testid="deck-delete-cancel-button">
                  Cancel
                </Button>
                <Button
                  variant="destructive"
                  disabled={!confirmMatches}
                  onClick={() => {
                    deleteDeck.mutate(deleteTarget.deck_id);
                    closeDeleteDialog();
                  }}
                  data-testid="deck-delete-forever-button"
                >
                  Delete Forever
                </Button>
              </div>
            </CardContent>
          </Card>
        </div>
      )}
    </Card>
  );
}
