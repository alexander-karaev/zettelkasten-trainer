import { useCallback, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import * as api from "@/lib/api";
import { idempotencyKey } from "@/lib/trainerTransport";
import type { Attachment } from "@/lib/types";
import { useErrorHandler } from "@/state/ErrorContext";
import { useFeedback } from "@/state/FeedbackContext";

interface StreamingState {
  presentationId: string;
  userText: string;
  assistantText: string;
  // 0..1 while attachments upload; null when the message has none.
  uploadProgress: number | null;
  // The server has handed the message to the model (its job_started event).
  started: boolean;
}

// Streams a tutor reply, buffering deltas locally for an instant "typing" feel, then refetches
// the full session once the stream completes -- the authoritative source for the live grade,
// persisted transcript, and queue state, all of which the streamed events don't carry.
export function useTutorChat(sessionId: string | null) {
  const [streaming, setStreaming] = useState<StreamingState | null>(null);
  const [sending, setSending] = useState(false);
  const queryClient = useQueryClient();
  const { showError } = useErrorHandler();
  const { setFeedback } = useFeedback();

  // Returns whether the send succeeded, so the caller can decide whether to clear its draft --
  // matching the old app's behavior of only clearing the input on success, never on failure.
  const send = useCallback(
    async (presentationId: string, message: string, attachments?: Attachment[]): Promise<boolean> => {
      if (!sessionId || (!message.trim() && !attachments?.length) || sending) return false;
      setSending(true);
      setStreaming({ presentationId, userText: message, assistantText: "", uploadProgress: attachments?.length ? 0 : null, started: false });
      const onUploadProgress = (fraction: number) =>
        setStreaming((prev) => (prev ? { ...prev, uploadProgress: fraction } : prev));
      const key = idempotencyKey("tutor");
      try {
        await api.tutorStream(
          sessionId,
          message,
          presentationId,
          key,
          (event) => {
            if (event.type === "job_started") {
              setStreaming((prev) => (prev ? { ...prev, started: true } : prev));
            } else if (event.type === "text_delta") {
              setStreaming((prev) =>
                prev ? { ...prev, assistantText: prev.assistantText + (event.text as string) } : prev,
              );
            }
          },
          attachments,
          attachments?.length ? onUploadProgress : undefined,
        );
        const refreshed = await api.getSession(sessionId);
        queryClient.setQueryData(["session", sessionId], refreshed.session);
        setFeedback("Tutor response saved.");
        return true;
      } catch (error) {
        showError(error);
        return false;
      } finally {
        setSending(false);
        setStreaming(null);
      }
    },
    [sessionId, sending, queryClient, showError, setFeedback],
  );

  return { send, sending, streaming };
}
