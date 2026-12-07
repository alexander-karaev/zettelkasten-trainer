import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Markdown } from "@/components/Markdown";
import { AttachButtons } from "@/components/AttachButtons";
import { ThinkingDots, UploadPie } from "@/components/ChatProgress";
import type { DraftFields } from "@/lib/api";
import { MAX_ATTACHMENTS_PER_MESSAGE, readAttachment } from "@/lib/attachment";
import { useKeepComposerVisible } from "@/hooks/useKeepComposerVisible";
import { useRenderLatex } from "@/hooks/useRenderLatex";
import { useConceptChatSend, useCurrentConceptChat, useDraftConceptFromChat } from "@/hooks/useConceptChat";
import { useErrorHandler } from "@/state/ErrorContext";
import type { Attachment } from "@/lib/types";

interface ConceptChatPanelProps {
  // The live contents of the Manual tab's title/markdown fields, if a draft is already open (even
  // one the user has hand-edited beyond what this chat says). Sent with every message and redraft
  // so the tutor treats it as the current source of truth, enabling "switch back and ask for a
  // refinement" instead of just restating the original chat.
  currentDraft: DraftFields;
  onDraftReady: (draft: { title: string; markdown: string; attachments: import("@/lib/types").AssetRef[] }) => void;
}

// A persisted, resumable chat with the same tutor used during review, for drafting a new concept
// from scratch or editing an existing one (optionally from a discussed screenshot). Global
// singleton -- there is at most one active chat, so there's nothing to switch
// between and no separate "New Chat" step; sending the first message creates one implicitly.
export function ConceptChatPanel({ currentDraft, onDraftReady }: ConceptChatPanelProps) {
  const { data: current } = useCurrentConceptChat();
  const chat = current?.chat ?? null;
  const messages = current?.messages ?? [];
  const { send, sending, streaming } = useConceptChatSend();
  const draftMutation = useDraftConceptFromChat();
  const { showError } = useErrorHandler();
  const [message, setMessage] = useState("");
  const [pendingAttachments, setPendingAttachments] = useState<Attachment[]>([]);
  const messageInputRef = useRef<HTMLTextAreaElement>(null);
  const composerRef = useRef<HTMLFormElement>(null);
  useKeepComposerVisible(composerRef);

  const transcriptRef = useRenderLatex<HTMLDivElement>([messages, streaming?.assistantText]);

  // Grows with the typed message (up to a cap, beyond which it scrolls) rather than staying a fixed
  // height -- resets back to its minimum height once the message is sent/cleared.
  useEffect(() => {
    const el = messageInputRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
  }, [message]);

  async function sendMessage() {
    const trimmed = message.trim();
    if (!trimmed && pendingAttachments.length === 0) return;
    const succeeded = await send(chat?.chat_id ?? null, trimmed, pendingAttachments, currentDraft);
    if (succeeded) {
      setMessage("");
      setPendingAttachments([]);
    }
  }

  return (
    <div className="space-y-2">
      <div
        ref={transcriptRef}
        className="max-h-72 space-y-2 overflow-y-auto rounded-md border border-[hsl(var(--border))] p-3"
        data-testid="concept-chat-transcript"
      >
        {!chat && messages.length === 0 && !streaming && (
          <p className="text-sm text-[hsl(var(--muted-foreground))]">
            Say hello, or attach a screenshot/PDF, to start capturing a concept.
          </p>
        )}
        {messages.map((entry) => (
          <div key={entry.message_id} className="text-sm" data-testid="concept-chat-message">
            <span className="mr-2 font-semibold uppercase text-[hsl(var(--muted-foreground))]">
              {entry.role === "assistant" ? "tutor" : "you"}
            </span>
            <Markdown text={entry.content} className="prose-trainer break-words" />
            {entry.attachments?.map((attachment) =>
              attachment.media_type.startsWith("image/") ? (
                <img
                  key={attachment.path}
                  src={`/api/${attachment.path}`}
                  alt="Attached"
                  className="mt-1 max-h-48 rounded border border-[hsl(var(--border))]"
                  data-testid="concept-chat-message-image"
                />
              ) : (
                <a
                  key={attachment.path}
                  href={`/api/${attachment.path}`}
                  target="_blank"
                  rel="noreferrer"
                  className="mt-1 block text-[hsl(var(--primary))] underline"
                  data-testid="concept-chat-message-pdf"
                >
                  📄 {attachment.filename ?? "attachment.pdf"}
                </a>
              ),
            )}
          </div>
        ))}
        {streaming && (
          <>
            <div className="text-sm">
              <span className="mr-2 font-semibold uppercase text-[hsl(var(--muted-foreground))]">you</span>
              <Markdown text={streaming.userText} className="prose-trainer break-words" />
            </div>
            <div className="text-sm">
              <span className="mr-2 font-semibold uppercase text-[hsl(var(--muted-foreground))]">tutor</span>
              {streaming.started && !streaming.assistantText ? (
                <ThinkingDots />
              ) : (
                <Markdown text={streaming.assistantText} className="prose-trainer break-words" />
              )}
            </div>
          </>
        )}
      </div>

      {pendingAttachments.length > 0 && (
        <div className="flex flex-wrap gap-2" data-testid="concept-chat-pending-attachments">
          {pendingAttachments.map((attachment, index) => (
            <div
              key={index}
              className="flex items-center gap-2 text-xs text-[hsl(var(--muted-foreground))]"
              data-testid={attachment.media_type.startsWith("image/") ? "concept-chat-pending-image" : "concept-chat-pending-pdf"}
            >
              <div className="relative flex h-10 w-10 items-center justify-center">
                {attachment.media_type.startsWith("image/") ? (
                  <img
                    src={`data:${attachment.media_type};base64,${attachment.data_base64}`}
                    alt="Attached"
                    className="h-10 w-10 rounded object-cover"
                  />
                ) : (
                  <span>📄</span>
                )}
                {streaming?.uploadProgress != null && streaming.uploadProgress < 1 && (
                  <UploadPie fraction={streaming.uploadProgress} />
                )}
              </div>
              <span>{attachment.filename}</span>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => setPendingAttachments((prev) => prev.filter((_, i) => i !== index))}
              >
                Remove
              </Button>
            </div>
          ))}
        </div>
      )}

      {/* Enter inserts a newline; only the Send button sends. The buttons are stacked in a column
          to the right so the message box gets the rest of the width. */}
      <form
        ref={composerRef}
        className="flex items-end gap-2"
        onSubmit={async (event) => {
          event.preventDefault();
          await sendMessage();
        }}
      >
        <Textarea
          ref={messageInputRef}
          value={message}
          onChange={(event) => setMessage(event.target.value)}
          placeholder="Tell the tutor about the concept, or attach a screenshot/PDF"
          rows={1}
          className="max-h-[200px] min-h-[7.75rem] min-w-0 flex-1 resize-none overflow-y-auto py-2"
          autoComplete="off"
          disabled={sending}
          data-testid="concept-chat-message-input"
        />
        <div className="flex flex-col gap-2">
          <AttachButtons
            disabled={sending}
            testIdPrefix="concept-chat"
            onFiles={async (files) => {
              try {
                const read = await Promise.all(files.map((file) => readAttachment(file)));
                setPendingAttachments((prev) => [...prev, ...read].slice(0, MAX_ATTACHMENTS_PER_MESSAGE));
              } catch (error) {
                showError(error);
              }
            }}
          />
          <Button type="submit" disabled={sending} data-testid="concept-chat-send-button">
            Send
          </Button>
        </div>
      </form>

      <Button
        type="button"
        variant="outline"
        disabled={!chat || messages.length === 0 || draftMutation.isPending}
        onClick={async () => {
          if (!chat) return;
          const result = await draftMutation.mutateAsync({ chatId: chat.chat_id, currentDraft });
          onDraftReady({
            title: result.draft.title,
            markdown: result.draft.markdown,
            attachments: result.attachments,
          });
        }}
        data-testid="concept-chat-draft-button"
      >
        Draft Concept
      </Button>
    </div>
  );
}
