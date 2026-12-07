import "fake-indexeddb/auto";
import { beforeEach, describe, expect, test } from "vitest";
import {
  addPendingAction,
  countPendingActions,
  getAllCachedConcepts,
  getAllCachedDecks,
  getAllOfflineSessions,
  getCachedConcept,
  getOfflineSession,
  getPendingActions,
  putCachedConcept,
  putOfflineSession,
  removePendingAction,
  replaceConceptsCache,
  replaceDecksCache,
  replaceOfflineSessions,
  type OfflineSession,
} from "./offlineStore";
import type { Concept, Deck } from "./types";

function concept(overrides: Partial<Concept> = {}): Concept {
  return {
    concept_id: "c1",
    deck_id: "deck-1",
    title: "Title",
    markdown: "Body",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    source_revision: null,
    archived: 0,
    roam_node_id: null,
    roam_dropbox_sync_pending: 0,
    ...overrides,
  };
}

function offlineSession(deckId: string, overrides: Partial<OfflineSession> = {}): OfflineSession {
  return {
    deck_id: deckId,
    session_id: `session-${deckId}`,
    synced_at: "2026-01-01T00:00:00Z",
    items: [],
    state: null,
    local_ratings: {},
    ...overrides,
  };
}

function deck(overrides: Partial<Deck> = {}): Deck {
  return {
    deck_id: "deck-1",
    title: "Title",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    source_revision: null,
    active_question_count: 0,
    due_count: 0,
    ...overrides,
  };
}

// fake-indexeddb has no built-in reset between tests -- indexedDB.deleteDatabase before each test
// keeps these isolated the same way a fresh browser profile would be.
beforeEach(() => indexedDB.deleteDatabase("trainer-offline"));

describe("offlineStore", () => {
  test("round-trips an offline session by deck id, including local progress", async () => {
    await putOfflineSession(offlineSession("deck-1", { local_ratings: { q1: 2 } }));
    const session = await getOfflineSession("deck-1");
    expect(session?.session_id).toBe("session-deck-1");
    expect(session?.local_ratings).toEqual({ q1: 2 });
    expect(await getOfflineSession("deck-2")).toBeUndefined();
  });

  test("replacing the concepts cache clears stale entries, not just adds new ones", async () => {
    await replaceConceptsCache([concept({ concept_id: "c1" }), concept({ concept_id: "c2" })]);
    expect(await getAllCachedConcepts()).toHaveLength(2);

    await replaceConceptsCache([concept({ concept_id: "c3" })]);

    expect(await getAllCachedConcepts()).toHaveLength(1);
    expect(await getCachedConcept("c1")).toBeUndefined();
    expect((await getCachedConcept("c3"))?.concept_id).toBe("c3");
  });

  test("replacing the decks cache clears stale entries, not just adds new ones", async () => {
    await replaceDecksCache([deck({ deck_id: "deck-1" }), deck({ deck_id: "deck-2" })]);
    expect(await getAllCachedDecks()).toHaveLength(2);

    await replaceDecksCache([deck({ deck_id: "deck-3" })]);

    const remaining = await getAllCachedDecks();
    expect(remaining).toHaveLength(1);
    expect(remaining[0].deck_id).toBe("deck-3");
  });

  test("replacing offline sessions on sync drops decks that are no longer there", async () => {
    await replaceOfflineSessions([offlineSession("deck-1"), offlineSession("deck-2")]);
    await replaceOfflineSessions([offlineSession("deck-2"), offlineSession("deck-3")]);

    const sessions = await getAllOfflineSessions();

    expect(sessions.map((session) => session.deck_id).sort()).toEqual(["deck-2", "deck-3"]);
  });

  test("putCachedConcept updates a single entry optimistically", async () => {
    await replaceConceptsCache([concept({ concept_id: "c1", title: "Old" })]);
    await putCachedConcept(concept({ concept_id: "c1", title: "New" }));
    expect((await getCachedConcept("c1"))?.title).toBe("New");
  });

  test("pending actions are returned in the order they were queued, not key order", async () => {
    await addPendingAction({ id: "b", type: "rate", payload: {}, created_at: "2026-01-01T00:00:02Z" });
    await addPendingAction({ id: "a", type: "rate", payload: {}, created_at: "2026-01-01T00:00:01Z" });

    const actions = await getPendingActions();

    expect(actions.map((action) => action.id)).toEqual(["a", "b"]);
    expect(await countPendingActions()).toBe(2);

    await removePendingAction("a");
    expect((await getPendingActions()).map((action) => action.id)).toEqual(["b"]);
  });
});
