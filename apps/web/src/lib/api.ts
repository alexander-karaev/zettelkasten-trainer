import { apiJson, apiStream, type StreamEvent } from "./trainerTransport";
import type {
  Assessment,
  AssetRef,
  Attachment,
  Concept,
  ConceptChat,
  ConceptChatMessage,
  ConceptDraft,
  Deck,
  RoamGraph,
  RoamNode,
  Session,
} from "./types";

// An external service the server depends on that failed a real operation and hasn't succeeded
// since. While any is open the app is blocked -- see ServiceProblemScreen.
export interface ServiceProblem {
  service: "anthropic" | "git_remote" | "dropbox" | "grading";
  label: string;
  error: string;
  fix: string;
  failing_since: string;
  last_failed_at: string;
}

export interface Health {
  model_gateway: string;
  dropbox_configured: boolean;
  pending_roam_dropbox_sync_count: number;
  service_problems: ServiceProblem[];
}

export function getHealth() {
  return apiJson<Health>("/api/health");
}

export function recheckServices() {
  return apiJson<Health>("/api/health/recheck", { method: "POST", body: {} });
}

export function listDecks() {
  return apiJson<{ decks: Deck[] }>("/api/decks");
}

export function createDeck(title: string, idempotencyKey: string) {
  return apiJson<{ deck: Deck }>("/api/decks", { method: "POST", body: { title, idempotency_key: idempotencyKey } });
}

export function getDeck(deckId: string) {
  return apiJson<{ deck: Deck; concepts: Concept[] }>(`/api/decks/${deckId}`);
}

export function deleteDeck(deckId: string, idempotencyKey: string) {
  return apiJson<{ deck: Deck }>(`/api/decks/${deckId}`, {
    method: "DELETE",
    body: { idempotency_key: idempotencyKey },
  });
}

export function createConcept(
  deckId: string | null,
  title: string,
  markdown: string,
  idempotencyKey: string,
  attachments?: AssetRef[],
) {
  return apiJson<{ concept: Concept }>("/api/concepts", {
    method: "POST",
    body: { deck_id: deckId, title, markdown, idempotency_key: idempotencyKey, attachments },
  });
}

export function listConcepts() {
  return apiJson<{ concepts: Concept[] }>("/api/concepts");
}

export function getConcept(conceptId: string) {
  return apiJson<{ concept: Concept }>(`/api/concepts/${conceptId}`);
}

export function promoteConceptToRoamNode(conceptId: string, idempotencyKey: string) {
  return apiJson<{ concept: Concept }>(`/api/concepts/${conceptId}/promote-to-roam-node`, {
    method: "POST",
    body: { idempotency_key: idempotencyKey },
  });
}

export function assignConceptToDeck(conceptId: string, deckId: string | null, idempotencyKey: string) {
  return apiJson<{ concept: Concept }>(`/api/concepts/${conceptId}/assign-deck`, {
    method: "POST",
    body: { deck_id: deckId, idempotency_key: idempotencyKey },
  });
}

export function updateConcept(
  conceptId: string,
  title: string,
  markdown: string,
  idempotencyKey: string,
  attachments?: AssetRef[],
) {
  return apiJson<{ concept: Concept }>(`/api/concepts/${conceptId}`, {
    method: "PUT",
    body: { title, markdown, idempotency_key: idempotencyKey, attachments },
  });
}

// Starts a concept-editing chat decoupled from the review session it may have been opened from:
// seeded with a copy of a review presentation's tutor discussion (if any), but nothing sent in it
// afterward is ever appended back to that presentation's own history.
export function startConceptEditChat(conceptId: string, presentationId: string | null, idempotencyKey: string) {
  return apiJson<{ chat: ConceptChat; concept: Concept }>(`/api/concepts/${conceptId}/edit-chat`, {
    method: "POST",
    body: { presentation_id: presentationId, idempotency_key: idempotencyKey },
  });
}

// Every deck's open session, for reviewing with no connection. Opens a session
// for any deck with cards due and none open -- the device itself never creates sessions.
export function syncOfflineSessions() {
  return apiJson<{ synced_at: string; sessions: import("./offlineStore").OfflineSessionSnapshot[] }>(
    "/api/offline-sessions",
    { method: "POST", body: {} },
  );
}

export interface OfflineRatingOutcome {
  // "superseded": the card was reviewed on the server since the device's snapshot (server wins).
  // "not_due": the card is no longer in the deck's session (retired, or no longer due).
  outcome: "applied" | "superseded" | "not_due";
}

// Replays one offline rating by question, not by "whatever is focused".
export function rateOfflineQuestion(
  deckId: string,
  rating: { session_id: string | null; question_id: string; label: string; based_on_attempts?: number },
  idempotencyKey: string,
) {
  return apiJson<OfflineRatingOutcome>(`/api/decks/${deckId}/offline-ratings`, {
    method: "POST",
    body: { ...rating, idempotency_key: idempotencyKey },
  });
}

export function startSession(deckId: string, idempotencyKey: string) {
  return apiJson<{ session: Session }>(`/api/decks/${deckId}/sessions`, {
    method: "POST",
    body: { idempotency_key: idempotencyKey },
  });
}

export function getSession(sessionId: string) {
  return apiJson<{ session: Session }>(`/api/sessions/${sessionId}`);
}

export function advanceSession(sessionId: string, idempotencyKey: string) {
  return apiJson<{ session: Session }>(`/api/sessions/${sessionId}/next`, {
    method: "POST",
    body: { idempotency_key: idempotencyKey },
  });
}

export function showAnswer(sessionId: string, idempotencyKey: string) {
  return apiJson<{ session: Session }>(`/api/sessions/${sessionId}/show-answer`, {
    method: "POST",
    body: { idempotency_key: idempotencyKey },
  });
}

export function rateFocusedPresentation(
  sessionId: string,
  label: string,
  presentationId: string,
  idempotencyKey: string,
) {
  return apiJson<{ session: Session }>(`/api/sessions/${sessionId}/ratings`, {
    method: "POST",
    body: { label, presentation_id: presentationId, idempotency_key: idempotencyKey },
  });
}

export function focusPresentation(sessionId: string, presentationId: string, idempotencyKey: string) {
  return apiJson<{ session: Session }>(`/api/sessions/${sessionId}/focus`, {
    method: "POST",
    body: { presentation_id: presentationId, idempotency_key: idempotencyKey },
  });
}

export function submitAttempt(
  sessionId: string,
  conceptId: string,
  questionId: string,
  answerMarkdown: string,
  idempotencyKey: string,
) {
  return apiJson<{ attempt: unknown; assessment: Assessment; schedule_decision: unknown; session: Session }>(
    `/api/sessions/${sessionId}/attempts`,
    {
      method: "POST",
      body: {
        concept_id: conceptId,
        question_id: questionId,
        answer_markdown: answerMarkdown,
        idempotency_key: idempotencyKey,
      },
    },
  );
}

export function finishSession(sessionId: string, idempotencyKey: string) {
  return apiJson<{ session: Session; grading_concept_count: number }>(`/api/sessions/${sessionId}/finish`, {
    method: "POST",
    body: { idempotency_key: idempotencyKey },
  });
}

export function finishPresentation(sessionId: string, presentationId: string, idempotencyKey: string) {
  return apiJson<{ verdict: "graded" | "ungraded"; label: string | null; session: Session }>(
    `/api/sessions/${sessionId}/finish-presentation`,
    {
      method: "POST",
      body: { presentation_id: presentationId, idempotency_key: idempotencyKey },
    },
  );
}

export function tutorStream(
  sessionId: string,
  message: string,
  presentationId: string,
  idempotencyKey: string,
  onEvent: (event: StreamEvent) => void,
  attachments?: Attachment[],
  onUploadProgress?: (fraction: number) => void,
) {
  return apiStream(
    `/api/sessions/${sessionId}/tutor-stream`,
    { message, presentation_id: presentationId, idempotency_key: idempotencyKey, attachments },
    onEvent,
    { onUploadProgress },
  );
}

// The sole source of truth for "what's the current concept chat" -- chat is null
// when none is active. Callers re-fetch this rather than caching a chat_id across a save/discard.
export function getCurrentConceptChat() {
  return apiJson<{ chat: ConceptChat | null; messages: ConceptChatMessage[] }>("/api/concept-chats/current");
}

export interface DraftFields {
  title: string;
  markdown: string;
}

// chatId=null means "no chat is active yet, create one" -- there's no separate "New Chat" step.
export function conceptChatStream(
  chatId: string | null,
  message: string,
  idempotencyKey: string,
  onEvent: (event: StreamEvent) => void,
  attachments?: Attachment[],
  currentDraft?: DraftFields,
  onUploadProgress?: (fraction: number) => void,
) {
  const path = chatId ? `/api/concept-chats/${chatId}/messages` : "/api/concept-chats/current/messages";
  return apiStream(
    path,
    { message, idempotency_key: idempotencyKey, attachments, current_draft: currentDraft },
    onEvent,
    { onUploadProgress },
  );
}

// Concludes the current active chat -- reason "saved" (with the concept it produced) or
// "discarded". expected_chat_id guards against a stale reference (e.g. a second tab) discarding
// or mis-attributing a chat that's already been superseded.
export function concludeConceptChat(
  chatId: string,
  reason: "saved" | "discarded",
  conceptId: string | null,
  idempotencyKey: string,
) {
  return apiJson<{ chat: ConceptChat | null }>(`/api/concept-chats/${chatId}/conclude`, {
    method: "POST",
    body: { reason, concept_id: conceptId, idempotency_key: idempotencyKey },
  });
}

export function draftConceptFromChat(chatId: string, currentDraft?: DraftFields) {
  return apiJson<{ draft: ConceptDraft; attachments: AssetRef[] }>(`/api/concept-chats/${chatId}/draft-concept`, {
    method: "POST",
    body: { current_draft: currentDraft },
  });
}

export function syncRoamNodes(nodes: { path: string; content: string }[], idempotencyKey: string) {
  return apiJson<{ indexed_node_ids: string[]; affected_concept_ids: string[] }>("/api/roam-nodes/sync", {
    method: "POST",
    body: { nodes, idempotency_key: idempotencyKey },
  });
}

export function listUnconvertedRoamNodes() {
  return apiJson<{ roam_nodes: RoamNode[] }>("/api/roam-nodes");
}

export function createConceptFromRoamNode(nodeId: string, deckId: string, idempotencyKey: string) {
  return apiJson<{ concept: Concept }>(`/api/roam-nodes/${nodeId}/assign-deck`, {
    method: "POST",
    body: { deck_id: deckId, idempotency_key: idempotencyKey },
  });
}

export function getRoamNode(nodeId: string) {
  return apiJson<{ node: RoamNode }>(`/api/roam-nodes/${nodeId}`);
}

export function getRoamNodeGraph(nodeId: string, radius: number) {
  return apiJson<RoamGraph>(`/api/roam-nodes/${nodeId}/graph?radius=${radius}`);
}
