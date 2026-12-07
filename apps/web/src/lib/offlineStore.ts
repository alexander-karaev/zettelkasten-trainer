import type { OfflineQueueState } from "./offlineQueue";
import type { Concept, Deck } from "./types";

const DB_NAME = "trainer-offline";
const DB_VERSION = 3;
// Replaced in v3 by OFFLINE_SESSIONS; deleted on upgrade.
const LEGACY_OFFLINE_BATCHES = "offlineBatches";
const OFFLINE_SESSIONS = "offlineSessions";
const CONCEPTS_CACHE = "conceptsCache";
const DECKS_CACHE = "decksCache";
const PENDING_ACTIONS = "pendingActions";

export interface OfflineSessionItem {
  concept_id: string;
  concept_title: string;
  question_id: string;
  user_question_markdown: string;
  hidden_reference_answer: string;
  // How many reviews this question had on the server when the snapshot was taken -- an offline
  // rating is only applied if nobody has reviewed it since (server wins).
  prior_attempts: number;
}

// One deck's open server session as /api/offline-sessions returns it. session_id null means the
// deck has nothing due and no session, so it can't be reviewed offline.
export interface OfflineSessionSnapshot {
  deck_id: string;
  session_id: string | null;
  queue_state: OfflineQueueState | null;
  items: OfflineSessionItem[];
}

// A snapshot plus this device's progress through it since the last sync.
export interface OfflineSession {
  deck_id: string;
  session_id: string | null;
  synced_at: string;
  items: OfflineSessionItem[];
  state: OfflineQueueState | null;
  // Offline ratings per question since the snapshot, so a second rating of the same card (Again,
  // then Good) is checked against the count including the first.
  local_ratings: Record<string, number>;
}

export type PendingActionType = "rate" | "create_concept" | "update_concept" | "promote_to_roam";

export interface PendingAction<TPayload = unknown> {
  // The idempotency key the eventual API call will use -- generated when the action was queued,
  // not at replay time, so a replay that's itself interrupted and retried stays safe.
  id: string;
  type: PendingActionType;
  payload: TPayload;
  created_at: string;
}

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, DB_VERSION);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (db.objectStoreNames.contains(LEGACY_OFFLINE_BATCHES)) {
        db.deleteObjectStore(LEGACY_OFFLINE_BATCHES);
      }
      if (!db.objectStoreNames.contains(OFFLINE_SESSIONS)) {
        db.createObjectStore(OFFLINE_SESSIONS, { keyPath: "deck_id" });
      }
      if (!db.objectStoreNames.contains(CONCEPTS_CACHE)) {
        db.createObjectStore(CONCEPTS_CACHE, { keyPath: "concept_id" });
      }
      if (!db.objectStoreNames.contains(DECKS_CACHE)) {
        db.createObjectStore(DECKS_CACHE, { keyPath: "deck_id" });
      }
      if (!db.objectStoreNames.contains(PENDING_ACTIONS)) {
        db.createObjectStore(PENDING_ACTIONS, { keyPath: "id" });
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

function withStore<T>(
  storeName: string,
  mode: IDBTransactionMode,
  run: (store: IDBObjectStore) => void,
  collect: () => T,
): Promise<T> {
  return openDb().then(
    (db) =>
      new Promise<T>((resolve, reject) => {
        const tx = db.transaction(storeName, mode);
        const store = tx.objectStore(storeName);
        let result: T;
        tx.oncomplete = () => {
          db.close();
          resolve(result);
        };
        tx.onerror = () => {
          db.close();
          reject(tx.error);
        };
        run(store);
        result = collect();
      }),
  );
}

function requestAsPromise<T>(storeName: string, mode: IDBTransactionMode, run: (store: IDBObjectStore) => IDBRequest<T>): Promise<T> {
  return openDb().then(
    (db) =>
      new Promise<T>((resolve, reject) => {
        const tx = db.transaction(storeName, mode);
        const request = run(tx.objectStore(storeName));
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
        tx.oncomplete = () => db.close();
      }),
  );
}

// Replaces every deck's offline session with a fresh sync. Only called once every pending offline
// rating has been replayed, so no local progress is lost by discarding the old state.
export function replaceOfflineSessions(sessions: OfflineSession[]): Promise<void> {
  return withStore(
    OFFLINE_SESSIONS,
    "readwrite",
    (store) => {
      store.clear();
      for (const session of sessions) store.put(session);
    },
    () => undefined,
  );
}

export function getOfflineSession(deckId: string): Promise<OfflineSession | undefined> {
  return requestAsPromise(OFFLINE_SESSIONS, "readonly", (store) => store.get(deckId));
}

export function putOfflineSession(session: OfflineSession): Promise<void> {
  return requestAsPromise(OFFLINE_SESSIONS, "readwrite", (store) => store.put(session)).then(() => undefined);
}

export function getAllOfflineSessions(): Promise<OfflineSession[]> {
  return requestAsPromise(OFFLINE_SESSIONS, "readonly", (store) => store.getAll());
}

// Replaces the entire concepts cache with a fresh snapshot -- "prepare for offline" always
// refetches the full list, so stale entries from a since-deleted concept don't linger.
export function replaceConceptsCache(concepts: Concept[]): Promise<void> {
  return withStore(
    CONCEPTS_CACHE,
    "readwrite",
    (store) => {
      store.clear();
      for (const concept of concepts) store.put(concept);
    },
    () => undefined,
  );
}

export function getCachedConcept(conceptId: string): Promise<Concept | undefined> {
  return requestAsPromise(CONCEPTS_CACHE, "readonly", (store) => store.get(conceptId));
}

export function getAllCachedConcepts(): Promise<Concept[]> {
  return requestAsPromise(CONCEPTS_CACHE, "readonly", (store) => store.getAll());
}

// Same deliberate-pre-fetch-snapshot pattern as the concepts cache: "prepare for offline" always
// refetches the full deck list, so a renamed or deleted deck doesn't linger. This is what lets
// useDecks() still have something to render after a reload while offline -- react-query's own
// cache is in-memory only and doesn't survive that, and selectedDeckId (App.tsx) is derived from
// whatever this list contains.
export function replaceDecksCache(decks: Deck[]): Promise<void> {
  return withStore(
    DECKS_CACHE,
    "readwrite",
    (store) => {
      store.clear();
      for (const deck of decks) store.put(deck);
    },
    () => undefined,
  );
}

export function getAllCachedDecks(): Promise<Deck[]> {
  return requestAsPromise(DECKS_CACHE, "readonly", (store) => store.getAll());
}

// Optimistic local update for a queued create/update, so the cache reflects it immediately rather
// than waiting for replay -- see offlineSync.ts.
export function putCachedConcept(concept: Concept): Promise<void> {
  return requestAsPromise(CONCEPTS_CACHE, "readwrite", (store) => store.put(concept)).then(() => undefined);
}

export function addPendingAction(action: PendingAction): Promise<void> {
  return requestAsPromise(PENDING_ACTIONS, "readwrite", (store) => store.add(action)).then(() => undefined);
}

// Always returns actions in the order they were queued -- callers (offlineSync.ts) must replay
// strictly in this order.
export function getPendingActions(): Promise<PendingAction[]> {
  return requestAsPromise(PENDING_ACTIONS, "readonly", (store) => store.getAll()).then((actions) =>
    actions.slice().sort((a, b) => a.created_at.localeCompare(b.created_at)),
  );
}

export function removePendingAction(id: string): Promise<void> {
  return requestAsPromise(PENDING_ACTIONS, "readwrite", (store) => store.delete(id)).then(() => undefined);
}

export function countPendingActions(): Promise<number> {
  return requestAsPromise(PENDING_ACTIONS, "readonly", (store) => store.count());
}
