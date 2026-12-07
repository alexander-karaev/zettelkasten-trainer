import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Markdown } from "@/components/Markdown";
import { RoamViewer } from "@/components/RoamViewer";
import { useRenderLatex } from "@/hooks/useRenderLatex";
import { useDecks } from "@/hooks/useDecks";
import { useOfflineReview } from "@/hooks/useOfflineReview";
import { useOnlineStatus } from "@/hooks/useOnlineStatus";
import {
  useAdvanceSession,
  useFinishSession,
  useRatePresentation,
  useSession,
  useShowAnswer,
  useStartSession,
} from "@/hooks/useSession";
import { useAppState } from "@/state/AppStateContext";
import { useFeedback } from "@/state/FeedbackContext";
import type { RatingLabel } from "@/lib/types";

const RATING_LABELS: RatingLabel[] = ["Again", "Hard", "Good", "Easy"];

export function ReviewPanel() {
  const { selectedDeckId, sessionId, reviewRequest, takeReviewRequest, setActiveTab } = useAppState();
  const { data: decks = [] } = useDecks();
  const { message: feedback, setFeedback, setHomeNotice, setGradingSessionId } = useFeedback();
  const queryClient = useQueryClient();
  const currentSessionIdRef = useRef(sessionId);
  currentSessionIdRef.current = sessionId;
  const online = useOnlineStatus();
  // Both sides are always called (rules of hooks) -- only one side's results are actually used
  // below, chosen by `online`. The offline hook is cheap and inert until its own startSession is
  // called, so there's no cost to keeping it mounted while online.
  const { data: onlineSession } = useSession(sessionId);
  const onlineStartSession = useStartSession();
  const onlineAdvanceSession = useAdvanceSession(sessionId);
  const onlineShowAnswer = useShowAnswer(sessionId);
  const onlineRate = useRatePresentation(sessionId);
  const onlineFinishSession = useFinishSession(sessionId);
  const offline = useOfflineReview(selectedDeckId);

  const session = online ? onlineSession : offline.session;
  const startSession = online ? onlineStartSession : offline.startSession;
  const advanceSession = online ? onlineAdvanceSession : offline.advanceSession;
  const showAnswer = online ? onlineShowAnswer : offline.showAnswer;
  const rate = online ? onlineRate : offline.rate;
  const finishSession = online ? onlineFinishSession : offline.finishSession;

  // The deck's Review button is the only way in, and it replaces the old Start button: each press
  // starts (or resumes) the deck's session, online or from the offline cache.
  useEffect(() => {
    if (!takeReviewRequest() || !selectedDeckId) return;
    setFeedback("");
    setHomeNotice("");
    setGradingSessionId(null);
    startSession.mutate(selectedDeckId);
    // Only a new Review press should start a session, not a re-render or reconnect.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reviewRequest]);

  // A real double-click can dispatch both click events before React re-renders the button as
  // disabled via rate.isPending (a state update, not synchronous) -- a ref is checked and set
  // immediately, synchronously, so the second click of the same gesture is always caught.
  const ratingSubmittedRef = useRef(false);
  const [roamViewerNodeId, setRoamViewerNodeId] = useState<string | null>(null);

  const deckTitle = decks.find((deck) => deck.deck_id === selectedDeckId)?.title;
  const sessionActive = session?.status === "active";
  const active = sessionActive ? (session?.active_item ?? null) : null;
  const questionText = active
    ? `${active.concept_title}\n\n${active.user_question_markdown}\n\n${active.source} question ${active.question_id}`
    : session
      ? sessionActive
        ? "No queued question."
        : "Session finished -- nothing left to review in this deck right now."
      : online
        ? "Starting…"
        : "Offline, and this deck had no session at the last Sync -- reconnect and Sync to review it.";
  const questionRef = useRenderLatex<HTMLDivElement>([questionText]);
  const referenceRef = useRenderLatex<HTMLDivElement>([active?.hidden_reference_answer]);

  const showRatingButtons = sessionActive && active?.answer_revealed && active.status !== "manual_rated";
  const showAnswerButtonVisible = sessionActive && active && !active.answer_revealed;

  return (
    <Card>
      <CardHeader>
        <CardTitle data-testid="review-deck-title">
          Review{deckTitle ? `: ${deckTitle}` : ""}
        </CardTitle>
        <span className="text-sm text-[hsl(var(--muted-foreground))]" data-testid="queue-status">
          {session
            ? `${session.status} | ordinary ${session.queue_counts.ordinary} | retries ${session.queue_counts.retries}`
            : "No session"}
        </span>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="flex flex-wrap gap-2">
          <Button
            variant="secondary"
            onClick={() => {
              setFeedback("");
              advanceSession.mutate(undefined);
            }}
            disabled={!sessionActive}
            data-testid="next-question-button"
          >
            Next
          </Button>
          <Button
            variant="outline"
            onClick={() => {
              const finishedSessionId = sessionId;
              finishSession.mutate(undefined, {
                // The session is over, so there's nothing left to do here: back to the decks,
                // whose due counts no longer include the concepts now being graded. Unless the
                // user has meanwhile opened another deck's review -- a late reply mustn't yank
                // them out of it.
                onSuccess: (result) => {
                  const grading = (result as { grading_concept_count?: number } | undefined)?.grading_concept_count ?? 0;
                  setHomeNotice(
                    grading > 0
                      ? `Session finished. Grading ${grading} concept${grading === 1 ? "" : "s"} from your chat in the background.`
                      : "Session finished.",
                  );
                  setGradingSessionId(grading > 0 ? finishedSessionId : null);
                  queryClient.invalidateQueries({ queryKey: ["decks"] });
                  if (currentSessionIdRef.current === finishedSessionId) setActiveTab("decks");
                },
              });
            }}
            disabled={!sessionActive || finishSession.isPending}
            data-testid="finish-session-button"
          >
            {finishSession.isPending ? "Finishing…" : "Finish Session"}
          </Button>
          {/* The Roam Viewer needs the server; offline, a card's own roam_node_id is never set
              on the synthesized active_item anyway (see useOfflineReview.ts), so this naturally
              stays hidden without a separate online check. */}
          {active?.roam_node_id && (
            <Button
              variant="outline"
              onClick={() => setRoamViewerNodeId(active.roam_node_id)}
              data-testid="review-open-in-roam-button"
            >
              Open in Roam
            </Button>
          )}
        </div>

        <Markdown
          ref={questionRef}
          text={questionText}
          className="prose-trainer break-words rounded-md border border-[hsl(var(--border))] p-3 text-sm"
          data-testid="question-box"
        />

        {active?.answer_revealed && (
          <Markdown
            ref={referenceRef}
            text={active.hidden_reference_answer ?? ""}
            className="prose-trainer break-words rounded-md border border-[hsl(var(--border))] bg-[hsl(var(--muted))] p-3 text-sm"
            data-testid="reference-answer"
          />
        )}

        {showAnswerButtonVisible && (
          <Button variant="secondary" onClick={() => showAnswer.mutate(undefined)} data-testid="show-answer-button">
            Show Answer
          </Button>
        )}

        {showRatingButtons && (
          <div className="flex flex-wrap gap-2" data-testid="rating-buttons">
            {RATING_LABELS.map((label) => (
              <Button
                key={label}
                variant="outline"
                disabled={rate.isPending}
                onClick={() => {
                  if (!active || ratingSubmittedRef.current) return;
                  ratingSubmittedRef.current = true;
                  rate.mutate(
                    { label, presentationId: active.presentation_id },
                    { onSettled: () => { ratingSubmittedRef.current = false; } },
                  );
                }}
                data-testid={`rating-button-${label.toLowerCase()}`}
              >
                {label}
              </Button>
            ))}
          </div>
        )}

        {feedback && (
          <p className="text-sm text-[hsl(var(--muted-foreground))]" data-testid="feedback-box">
            {feedback}
          </p>
        )}
      </CardContent>
      {roamViewerNodeId && (
        <RoamViewer key={roamViewerNodeId} nodeId={roamViewerNodeId} onClose={() => setRoamViewerNodeId(null)} />
      )}
    </Card>
  );
}
