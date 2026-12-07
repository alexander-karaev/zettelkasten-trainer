// A faithful port of services/trainer/session_queue.py's pure queue-ordering functions, so
// offline ordering of ordinary items and Again-retries matches what the real server queue would
// do closely enough for replay (offlineSync.ts) to line up without drift in the common case.
// Operates purely over a deck's synced server session (OfflineSession, offlineStore.ts) -- no I/O.

export interface QueueItem {
  concept_id: string;
  question_id: string;
}

export interface RetryQueueItem extends QueueItem {
  enqueued_at: string;
  presented_count_at_enqueue: number;
  // Set for durable retries already due at "prepare for offline" time (mirrors _start_session);
  // never set for an Again picked up locally during the offline session itself.
  eligible_immediately?: boolean;
}

export interface PresentedQueueItem extends QueueItem {
  source: "ordinary" | "retry";
}

export interface OfflineQueueState {
  ordinary: QueueItem[];
  retries: RetryQueueItem[];
  current: PresentedQueueItem | null;
  presented_count: number;
  reviewed_concept_ids: string[];
  resolved_question_ids: string[];
}

export function newQueueState(ordinary: QueueItem[], retries: RetryQueueItem[] = []): OfflineQueueState {
  return {
    ordinary: [...ordinary],
    retries: [...retries],
    current: null,
    presented_count: 0,
    reviewed_concept_ids: [],
    resolved_question_ids: [],
  };
}

export function currentItem(state: OfflineQueueState): PresentedQueueItem | null {
  return state.current;
}

export function isComplete(state: OfflineQueueState): boolean {
  return !state.current && state.ordinary.length === 0 && state.retries.length === 0;
}

function present(
  item: QueueItem,
  state: OfflineQueueState,
  source: "ordinary" | "retry",
): [PresentedQueueItem, OfflineQueueState] {
  const presented: PresentedQueueItem = { concept_id: item.concept_id, question_id: item.question_id, source };
  return [presented, { ...state, presented_count: state.presented_count + 1, current: presented }];
}

// Mirrors _eligible_retry_index's three rules exactly: a durable retry due at prepare-time
// (eligible_immediately), a same-session Again once at least 2 other items have been shown since,
// or once 120 seconds have elapsed since it was requeued.
function eligibleRetryIndex(state: OfflineQueueState, nowIso: string): number | null {
  const now = new Date(nowIso).getTime();
  for (let index = 0; index < state.retries.length; index++) {
    const item = state.retries[index];
    if (item.eligible_immediately) return index;
    if (state.presented_count - item.presented_count_at_enqueue >= 2) return index;
    const enqueued = new Date(item.enqueued_at).getTime();
    if ((now - enqueued) / 1000 >= 120) return index;
  }
  return null;
}

// Chooses the next eligible retry or ordinary item when no item is current.
export function advanceToNext(
  state: OfflineQueueState,
  nowIso: string = new Date().toISOString(),
): [PresentedQueueItem | null, OfflineQueueState] {
  if (state.current) {
    throw new Error("Cannot advance while a question is already current");
  }
  const retryIndex = eligibleRetryIndex(state, nowIso);
  if (retryIndex !== null) {
    const retries = [...state.retries];
    const [item] = retries.splice(retryIndex, 1);
    return present(item, { ...state, retries }, "retry");
  }
  if (state.ordinary.length > 0) {
    const ordinary = [...state.ordinary];
    const item = ordinary.shift() as QueueItem;
    return present(item, { ...state, ordinary }, "ordinary");
  }
  if (state.retries.length > 0) {
    const retries = [...state.retries];
    const item = retries.shift() as RetryQueueItem;
    return present(item, { ...state, retries }, "retry");
  }
  return [null, state];
}

// Resolves the current item, requeueing it only when the rating is Again.
export function answerCurrent(
  state: OfflineQueueState,
  ratingLabel: string,
  nowIso: string = new Date().toISOString(),
): OfflineQueueState {
  const current = state.current;
  if (!current) throw new Error("No active question is currently presented");
  return ratePresented(state, current, ratingLabel, nowIso);
}

export function clearCurrent(state: OfflineQueueState): OfflineQueueState {
  return { ...state, current: null };
}

// Applies a manual rating to any presented item, even when it is no longer current -- mirrors
// rate_presented's dispatch to answer_current when the item IS current.
export function ratePresented(
  state: OfflineQueueState,
  item: QueueItem,
  ratingLabel: string,
  nowIso: string = new Date().toISOString(),
): OfflineQueueState {
  const current = state.current;
  const isCurrent = Boolean(current) && current!.concept_id === item.concept_id && current!.question_id === item.question_id;
  const { concept_id, question_id } = item;
  const reviewedConceptIds = state.reviewed_concept_ids.includes(concept_id)
    ? state.reviewed_concept_ids
    : [...state.reviewed_concept_ids, concept_id];
  const cleared = isCurrent ? { ...state, current: null } : state;
  if (ratingLabel === "Again") {
    const retries = [
      ...cleared.retries,
      { concept_id, question_id, enqueued_at: nowIso, presented_count_at_enqueue: cleared.presented_count },
    ];
    return { ...cleared, reviewed_concept_ids: reviewedConceptIds, retries };
  }
  if (!isCurrent && cleared.resolved_question_ids.includes(question_id)) {
    return { ...cleared, reviewed_concept_ids: reviewedConceptIds };
  }
  const resolvedQuestionIds = cleared.resolved_question_ids.includes(question_id)
    ? cleared.resolved_question_ids
    : [...cleared.resolved_question_ids, question_id];
  const retries = cleared.retries.filter((retry) => retry.question_id !== question_id);
  return { ...cleared, reviewed_concept_ids: reviewedConceptIds, resolved_question_ids: resolvedQuestionIds, retries };
}
