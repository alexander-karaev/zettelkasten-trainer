import * as api from "@/lib/api";
import * as offlineStore from "@/lib/offlineStore";
import type { OfflineSession, PendingAction } from "@/lib/offlineStore";
import type { AssetRef, RatingLabel } from "@/lib/types";

export interface CreateConceptPayload {
  deck_id: string | null;
  title: string;
  markdown: string;
  attachments?: AssetRef[];
}

export interface UpdateConceptPayload {
  concept_id: string;
  title: string;
  markdown: string;
  attachments?: AssetRef[];
}

export interface PromoteToRoamPayload {
  concept_id: string;
}

export interface RatePayload {
  deck_id: string;
  // The server session the rating was made in, and how many reviews the question had (on the
  // server, plus this device's earlier offline ratings of it) when it was rated. Absent on ratings
  // queued before this check existed; those replay without the conflict check.
  session_id?: string | null;
  based_on_attempts?: number;
  concept_id: string;
  concept_title?: string;
  question_id: string;
  label: RatingLabel;
}

// An offline rating the server didn't apply because it wins the conflict.
export interface DroppedRating {
  conceptTitle: string;
  reason: "superseded" | "not_due";
}

export interface OfflineSyncResult {
  succeeded: number;
  dropped: DroppedRating[];
  // Set when a genuine error (not a conflict) stopped replay partway through -- the remaining
  // actions, including the one that failed, are all still queued for the next attempt.
  stoppedOnError: boolean;
}

export interface SyncResult extends OfflineSyncResult {
  // Whether every deck's offline session was refreshed from the server. Only happens once the
  // replay finished, so local progress is never thrown away before it reached the server.
  refreshed: boolean;
  syncedAt: string | null;
  dueCount: number;
}

// Replays pendingActions strictly in the order they were queued, one at a time, removing each one
// only once the server has answered it -- so an interrupted sync (page closed, connection drops
// again mid-replay) never loses an unsynced action. A rating the server declines (it wins the
// conflict) is answered too, so it's removed and reported rather than retried forever.
export async function syncOfflineQueue(): Promise<OfflineSyncResult> {
  const actions = await offlineStore.getPendingActions();
  const dropped: DroppedRating[] = [];
  let succeeded = 0;
  let stoppedOnError = false;

  for (const action of actions) {
    try {
      const outcome = await replayOne(action);
      await offlineStore.removePendingAction(action.id);
      if (outcome === "applied") {
        succeeded += 1;
      } else {
        const rate = action.payload as RatePayload;
        dropped.push({ conceptTitle: rate.concept_title ?? rate.concept_id, reason: outcome });
      }
    } catch {
      stoppedOnError = true;
      break;
    }
  }
  return { succeeded, dropped, stoppedOnError };
}

async function replayOne(action: PendingAction): Promise<api.OfflineRatingOutcome["outcome"]> {
  switch (action.type) {
    case "create_concept": {
      const payload = action.payload as CreateConceptPayload;
      await api.createConcept(payload.deck_id, payload.title, payload.markdown, action.id, payload.attachments);
      return "applied";
    }
    case "update_concept": {
      const payload = action.payload as UpdateConceptPayload;
      await api.updateConcept(payload.concept_id, payload.title, payload.markdown, action.id, payload.attachments);
      return "applied";
    }
    case "promote_to_roam": {
      const payload = action.payload as PromoteToRoamPayload;
      await api.promoteConceptToRoamNode(payload.concept_id, action.id);
      return "applied";
    }
    case "rate": {
      const payload = action.payload as RatePayload;
      const result = await api.rateOfflineQuestion(
        payload.deck_id,
        {
          session_id: payload.session_id ?? null,
          question_id: payload.question_id,
          label: payload.label,
          ...(payload.based_on_attempts !== undefined ? { based_on_attempts: payload.based_on_attempts } : {}),
        },
        action.id,
      );
      return result.outcome;
    }
  }
}

export function remainingInSession(session: OfflineSession): number {
  const state = session.state;
  if (!state) return 0;
  return (state.current ? 1 : 0) + state.ordinary.length + state.retries.length;
}

// Fired after anything that changes the stored offline sessions, so views showing them (DeckPanel)
// re-read without polling.
export const OFFLINE_SESSIONS_CHANGED = "trainer:offline-sessions-changed";

let inFlight: Promise<SyncResult> | null = null;

// The one sync, shared by the Sync button, reconnecting, and the background timer:
// replay everything queued offline, then download every deck's open server session (opening one
// where cards are due) along with fresh concept and deck lists. Overlapping calls share one run.
export function syncAll(): Promise<SyncResult> {
  if (!inFlight) {
    inFlight = runSync().finally(() => {
      inFlight = null;
    });
  }
  return inFlight;
}

async function runSync(): Promise<SyncResult> {
  const replay = await syncOfflineQueue();
  if (replay.stoppedOnError) return { ...replay, refreshed: false, syncedAt: null, dueCount: 0 };
  const [snapshot, concepts, decks] = await Promise.all([
    api.syncOfflineSessions(),
    api.listConcepts(),
    api.listDecks(),
  ]);
  const sessions: OfflineSession[] = snapshot.sessions.map((session) => ({
    deck_id: session.deck_id,
    session_id: session.session_id,
    synced_at: snapshot.synced_at,
    items: session.items,
    state: session.queue_state,
    local_ratings: {},
  }));
  await Promise.all([
    offlineStore.replaceOfflineSessions(sessions),
    offlineStore.replaceConceptsCache(concepts.concepts),
    // Without this, a reload while offline leaves useDecks() with nothing to fall back to.
    offlineStore.replaceDecksCache(decks.decks),
  ]);
  window.dispatchEvent(new Event(OFFLINE_SESSIONS_CHANGED));
  return {
    ...replay,
    refreshed: true,
    syncedAt: snapshot.synced_at,
    dueCount: sessions.reduce((sum, session) => sum + remainingInSession(session), 0),
  };
}
