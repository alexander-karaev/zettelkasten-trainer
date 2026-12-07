import { useCallback, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import * as api from "@/lib/api";
import type { DraftFields } from "@/lib/api";
import { idempotencyKey } from "@/lib/trainerTransport";
import type { Attachment } from "@/lib/types";
import { useErrorHandler } from "@/state/ErrorContext";

// The sole source of truth for "what's current" -- never cache a chat_id locally
// across a save/discard boundary, always re-ask this instead.
export function useCurrentConceptChat() {
  return useQuery({
    queryKey: ["concept-chat-current"],
    queryFn: api.getCurrentConceptChat,
  });
}

interface StreamingState {
  userText: string;
  assistantText: string;
  // 0..1 while attachments upload; null when the message has none.
  uploadProgress: number | null;
  // The server has handed the message to the model (its job_started event).
  started: boolean;
}

// Mirrors useTutorChat's custom (non-react-query-mutation) streaming pattern: deltas are buffered
// locally for an instant "typing" feel, then the current chat is refetched once the stream
// completes -- the authoritative source for the persisted transcript and any stored attachment
// reference. chatId may be null (no chat active yet); the backend creates one on first message.
export function useConceptChatSend() {
  const [streaming, setStreaming] = useState<StreamingState | null>(null);
  const [sending, setSending] = useState(false);
  const queryClient = useQueryClient();
  const { showError } = useErrorHandler();

  const send = useCallback(
    async (
      chatId: string | null,
      message: string,
      attachments?: Attachment[],
      currentDraft?: DraftFields,
    ): Promise<boolean> => {
      if ((!message.trim() && !attachments?.length) || sending) return false;
      setSending(true);
      setStreaming({ userText: message, assistantText: "", uploadProgress: attachments?.length ? 0 : null, started: false });
      const onUploadProgress = (fraction: number) =>
        setStreaming((prev) => (prev ? { ...prev, uploadProgress: fraction } : prev));
      const key = idempotencyKey("concept-chat-msg");
      try {
        await api.conceptChatStream(
          chatId,
          message,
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
          currentDraft,
          attachments?.length ? onUploadProgress : undefined,
        );
        const refreshed = await api.getCurrentConceptChat();
        queryClient.setQueryData(["concept-chat-current"], refreshed);
        return true;
      } catch (error) {
        showError(error);
        return false;
      } finally {
        setSending(false);
        setStreaming(null);
      }
    },
    [sending, queryClient, showError],
  );

  return { send, sending, streaming };
}

// Concludes the current chat -- reason "saved" (pass the concept it produced) or "discarded".
export function useConcludeConceptChat() {
  const queryClient = useQueryClient();
  const { showError } = useErrorHandler();
  return useMutation({
    mutationFn: ({
      chatId,
      reason,
      conceptId,
    }: {
      chatId: string;
      reason: "saved" | "discarded";
      conceptId: string | null;
    }) => api.concludeConceptChat(chatId, reason, conceptId, idempotencyKey("concept-chat-conclude")),
    onSuccess: () => {
      queryClient.setQueryData(["concept-chat-current"], { chat: null, messages: [] });
    },
    onError: showError,
  });
}

export function useDraftConceptFromChat() {
  const { showError } = useErrorHandler();
  return useMutation({
    mutationFn: ({ chatId, currentDraft }: { chatId: string; currentDraft?: DraftFields }) =>
      api.draftConceptFromChat(chatId, currentDraft),
    onError: showError,
  });
}
