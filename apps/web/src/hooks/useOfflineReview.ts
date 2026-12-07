import { useCallback, useMemo, useState } from "react";
import { idempotencyKey } from "@/lib/trainerTransport";
import * as offlineStore from "@/lib/offlineStore";
import type { OfflineSession, OfflineSessionItem } from "@/lib/offlineStore";
import { advanceToNext, answerCurrent, clearCurrent, isComplete, type OfflineQueueState } from "@/lib/offlineQueue";
import { OFFLINE_SESSIONS_CHANGED, type RatePayload } from "@/lib/offlineSync";
import type { RatingLabel, Session } from "@/lib/types";
import { useFeedback } from "@/state/FeedbackContext";

// Mimics the {mutate, isPending} shape of the real react-query mutation hooks in useSession.ts,
// including the optional (args, { onSettled }) form ReviewPanel.tsx's rating buttons use, so its
// JSX can call startSession.mutate(...)/rate.mutate(...) etc. unchanged whether it's backed by
// this hook or the real online ones.
interface MutationLike<TArgs> {
  mutate: (args: TArgs, options?: { onSettled?: () => void; onSuccess?: (result?: unknown) => void }) => void;
  isPending: boolean;
}

function useMutationLike<TArgs>(run: (args: TArgs) => void | Promise<void>): MutationLike<TArgs> {
  const [isPending, setIsPending] = useState(false);
  const mutate = useCallback(
    (args: TArgs, options?: { onSettled?: () => void; onSuccess?: (result?: unknown) => void }) => {
      setIsPending(true);
      Promise.resolve(run(args))
        .then(() => options?.onSuccess?.())
        .finally(() => {
          setIsPending(false);
          options?.onSettled?.();
        });
    },
    [run],
  );
  return { mutate, isPending };
}

function toPresentationItem(item: { concept_id: string; question_id: string; source: "ordinary" | "retry" } | null, contentByQuestionId: Map<string, OfflineSessionItem>, revealed: boolean): Session["active_item"] {
  if (!item) return null;
  const content = contentByQuestionId.get(item.question_id);
  if (!content) return null;
  return {
    presentation_id: `offline:${item.question_id}`,
    concept_id: item.concept_id,
    concept_title: content.concept_title,
    roam_node_id: null,
    question_id: item.question_id,
    user_question_markdown: content.user_question_markdown,
    source: item.source,
    status: revealed ? "answer_revealed" : "presented",
    answer_revealed: revealed,
    messages: [],
    tutor_job: null,
    tutor_state: "idle",
    live_grade: null,
    ...(revealed ? { hidden_reference_answer: content.hidden_reference_answer } : {}),
  };
}

// Offline review works only on a deck's server session downloaded by the last Sync
// -- the device never creates one. Progress is saved back to IndexedDB after every
// step, so a reload (or closing the app) keeps your place until the next Sync replays it.
export function useOfflineReview(deckId: string | null) {
  const [stored, setStored] = useState<OfflineSession | null>(null);
  const [revealed, setRevealed] = useState(false);
  const { setFeedback } = useFeedback();

  const contentByQuestionId = useMemo(
    () => new Map((stored?.items ?? []).map((item) => [item.question_id, item])),
    [stored],
  );

  const session: Session | null = useMemo(() => {
    if (!deckId || !stored?.state || stored.deck_id !== deckId) return null;
    const state = stored.state;
    const active = toPresentationItem(state.current, contentByQuestionId, revealed);
    // Mirrors the server: a session ends on its own once nothing is left (no chats exist offline).
    return {
      session_id: stored.session_id ?? `offline:${deckId}`,
      deck_id: deckId,
      status: isComplete(state) ? "completed" : "active",
      created_at: "",
      updated_at: "",
      queue_counts: {
        ordinary: state.ordinary.length,
        retries: state.retries.length,
        has_current: Boolean(state.current),
      },
      active_item: active,
      presentations: [],
    };
  }, [deckId, stored, revealed, contentByQuestionId]);

  const save = useCallback(async (next: OfflineSession) => {
    setStored(next);
    await offlineStore.putOfflineSession(next);
    window.dispatchEvent(new Event(OFFLINE_SESSIONS_CHANGED));
  }, []);

  const startSession = useMutationLike<string>(async (targetDeckId) => {
    setRevealed(false);
    const offline = await offlineStore.getOfflineSession(targetDeckId);
    if (!offline?.session_id || !offline.state) {
      setStored(null);
      return;
    }
    await save({ ...offline, state: advanceIfEmpty(offline.state) });
  });

  const advanceSession = useMutationLike<void>(async () => {
    if (!stored?.state) return;
    setRevealed(false);
    await save({ ...stored, state: advanceIfEmpty(clearCurrent(stored.state)) });
  });

  const showAnswer = useMutationLike<void>(() => setRevealed(true));

  // Mirrors _rate_focused_presentation: records the rating, then immediately advances to the next
  // queued item in the same step, exactly like the real server does.
  const rate = useMutationLike<{ label: RatingLabel; presentationId: string }>(async ({ label }) => {
    if (!stored?.state?.current || !deckId) return;
    const current = stored.state.current;
    const item = contentByQuestionId.get(current.question_id);
    const earlierLocalRatings = stored.local_ratings[current.question_id] ?? 0;
    const payload: RatePayload = {
      deck_id: deckId,
      session_id: stored.session_id,
      based_on_attempts: (item?.prior_attempts ?? 0) + earlierLocalRatings,
      concept_id: current.concept_id,
      concept_title: item?.concept_title,
      question_id: current.question_id,
      label,
    };
    await offlineStore.addPendingAction({ id: idempotencyKey("offline-rating"), type: "rate", payload, created_at: new Date().toISOString() });
    setRevealed(false);
    await save({
      ...stored,
      state: advanceIfEmpty(answerCurrent(stored.state, label)),
      local_ratings: { ...stored.local_ratings, [current.question_id]: earlierLocalRatings + 1 },
    });
    setFeedback(`${label}: rating saved, will sync once you're back online.`);
  });

  const finishSession = useMutationLike<void>(() => {
    // The server session can only be finished online; offline, reviewing just stops. Ratings are
    // already queued, and the saved progress stays for the next time this deck is opened.
    setStored(null);
    setRevealed(false);
  });

  return { session, startSession, advanceSession, showAnswer, rate, finishSession };
}

function advanceIfEmpty(state: OfflineQueueState): OfflineQueueState {
  if (state.current) return state;
  const [, next] = advanceToNext(state);
  return next;
}
