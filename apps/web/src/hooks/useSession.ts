import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import * as api from "@/lib/api";
import { pendingMutationKey, clearPendingMutationKey } from "@/lib/trainerTransport";
import type { Session } from "@/lib/types";
import { useAppState } from "@/state/AppStateContext";
import { useErrorHandler } from "@/state/ErrorContext";
import { useFeedback } from "@/state/FeedbackContext";

const SESSION_POLL_MS = 600;

export function useSession(sessionId: string | null) {
  return useQuery({
    queryKey: ["session", sessionId],
    queryFn: () => api.getSession(sessionId as string).then((res) => res.session),
    enabled: Boolean(sessionId),
    // Mirrors the old app's syncSessionPolling: only poll while a background tutor job is
    // still streaming, so an idle session doesn't generate needless traffic.
    refetchInterval: (query) => {
      const session = query.state.data as Session | undefined;
      const running = session?.presentations?.some((p) => p.tutor_state === "running");
      return running ? SESSION_POLL_MS : false;
    },
  });
}

export function useStartSession() {
  const queryClient = useQueryClient();
  const { setSessionId, selectedDeckIdRef } = useAppState();
  const { showError } = useErrorHandler();
  return useMutation({
    mutationFn: async (deckId: string) => {
      const key = pendingMutationKey("session", deckId);
      const result = await api.startSession(deckId, key);
      clearPendingMutationKey("session", deckId, key);
      return result.session;
    },
    onSuccess: (session) => {
      // A late response for a deck the user has since navigated away from must not resurrect
      // that deck's session in the current view.
      if (session.deck_id !== selectedDeckIdRef.current) return;
      setSessionId(session.session_id);
      queryClient.setQueryData(["session", session.session_id], session);
    },
    onError: showError,
  });
}

function useSessionMutation<TArgs, TResult = Session>(
  mutationFn: (args: TArgs) => Promise<TResult>,
  onSettled?: (result: TResult) => void,
) {
  const queryClient = useQueryClient();
  const { showError } = useErrorHandler();
  return useMutation({
    mutationFn,
    onSuccess: (result: any) => {
      const session: Session | undefined = result?.session_id ? result : result?.session;
      if (session) {
        queryClient.setQueryData(["session", session.session_id], session);
      }
      onSettled?.(result);
    },
    onError: showError,
  });
}

export function useAdvanceSession(sessionId: string | null) {
  return useSessionMutation(async () => {
    if (!sessionId) throw new Error("No active session");
    const key = pendingMutationKey("next", sessionId);
    const result = await api.advanceSession(sessionId, key);
    clearPendingMutationKey("next", sessionId, key);
    return result.session;
  });
}

export function useShowAnswer(sessionId: string | null) {
  return useSessionMutation(async () => {
    if (!sessionId) throw new Error("No active session");
    const fingerprint = sessionId;
    const key = pendingMutationKey("show-answer", fingerprint);
    const result = await api.showAnswer(sessionId, key);
    clearPendingMutationKey("show-answer", fingerprint, key);
    return result.session;
  });
}

export function useRatePresentation(sessionId: string | null) {
  const { setFeedback } = useFeedback();
  return useSessionMutation(
    async ({ label, presentationId }: { label: string; presentationId: string }) => {
      if (!sessionId) throw new Error("No active session");
      const fingerprint = `${sessionId}:${presentationId}:${label}`;
      const key = pendingMutationKey("rating", fingerprint);
      const result = await api.rateFocusedPresentation(sessionId, label, presentationId, key);
      clearPendingMutationKey("rating", fingerprint, key);
      return { session: result.session, label };
    },
    ({ label }) => setFeedback(`${label}: manual rating saved.`),
  );
}

export function useFocusPresentation(sessionId: string | null) {
  return useSessionMutation(async (presentationId: string) => {
    if (!sessionId) throw new Error("No active session");
    const fingerprint = `${sessionId}:${presentationId}`;
    const key = pendingMutationKey("focus", fingerprint);
    const result = await api.focusPresentation(sessionId, presentationId, key);
    clearPendingMutationKey("focus", fingerprint, key);
    return result.session;
  });
}

export function useSubmitAttempt(sessionId: string | null) {
  return useSessionMutation(
    async ({ conceptId, questionId, answerMarkdown }: { conceptId: string; questionId: string; answerMarkdown: string }) => {
      if (!sessionId) throw new Error("No active session");
      const fingerprint = `${sessionId}:${conceptId}:${questionId}:${answerMarkdown}`;
      const key = pendingMutationKey("attempt", fingerprint);
      const result = await api.submitAttempt(sessionId, conceptId, questionId, answerMarkdown, key);
      clearPendingMutationKey("attempt", fingerprint, key);
      return result.session;
    },
  );
}

export function useFinishSession(sessionId: string | null) {
  return useSessionMutation(async () => {
    if (!sessionId) throw new Error("No active session");
    const key = pendingMutationKey("finish", sessionId);
    const result = await api.finishSession(sessionId, key);
    clearPendingMutationKey("finish", sessionId, key);
    return result;
  });
}

export function useFinishPresentation(sessionId: string | null) {
  const { setFeedback } = useFeedback();
  return useSessionMutation(
    async (presentationId: string) => {
      if (!sessionId) throw new Error("No active session");
      const fingerprint = `${sessionId}:${presentationId}`;
      const key = pendingMutationKey("finish-presentation", fingerprint);
      const result = await api.finishPresentation(sessionId, presentationId, key);
      clearPendingMutationKey("finish-presentation", fingerprint, key);
      return result;
    },
    (result) =>
      setFeedback(
        result.verdict === "ungraded"
          ? "Not enough in the last reply to grade -- left as it was."
          : `${result.label}: graded from chat.`,
      ),
  );
}
