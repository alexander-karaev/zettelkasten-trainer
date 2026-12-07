import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { GradeBadge } from "@/components/ui/badge";
import { Textarea } from "@/components/ui/textarea";
import { Markdown } from "@/components/Markdown";
import { AttachButtons } from "@/components/AttachButtons";
import { ThinkingDots, UploadPie } from "@/components/ChatProgress";
import { MAX_ATTACHMENTS_PER_MESSAGE, readAttachment } from "@/lib/attachment";
import { useKeepComposerVisible } from "@/hooks/useKeepComposerVisible";
import { useRenderLatex } from "@/hooks/useRenderLatex";
import { useStartConceptEditChat } from "@/hooks/useConcepts";
import { useFinishPresentation, useFocusPresentation, useSession } from "@/hooks/useSession";
import { useTutorChat } from "@/hooks/useTutorChat";
import { useErrorHandler } from "@/state/ErrorContext";
import { useAppState } from "@/state/AppStateContext";
import type { Attachment, AttachmentRef, TutorMessage } from "@/lib/types";

export function TutorPanel() {
  const { sessionId } = useAppState();
  const { data: session } = useSession(sessionId);
  const focusPresentation = useFocusPresentation(sessionId);
  const finishPresentation = useFinishPresentation(sessionId);
  const { send, sending, streaming } = useTutorChat(sessionId);
  const startEditChat = useStartConceptEditChat();
  const { showError } = useErrorHandler();
  const [message, setMessage] = useState("");
  const [pendingAttachments, setPendingAttachments] = useState<Attachment[]>([]);
  const messageInputRef = useRef<HTMLTextAreaElement>(null);
  const composerRef = useRef<HTMLFormElement>(null);
  useKeepComposerVisible(composerRef);

  const active = session?.active_item ?? null;
  // Once a presentation is resolved (manual-rated, or assessed by the async tutor-only evaluator),
  // its revealed answer and discussion stay available to the tutor as history for this concept's
  // *future* reviews, but showing it back to the user here would let them re-read an answer they
  // already saw -- exactly what active recall is supposed to prevent. Hide it from this list once
  // it's done; a retry gets an entirely new, blank presentation anyway (see _insert_presentation),
  // so there's nothing stale to carry forward into it.
  const presentations = (session?.presentations ?? []).filter(
    (presentation) =>
      (presentation.status !== "manual_rated" && presentation.status !== "assessed") ||
      presentation.presentation_id === active?.presentation_id,
  );
  const chatClosed = !session || session.status !== "active" || active?.status === "manual_rated";

  useEffect(() => {
    setMessage("");
    setPendingAttachments([]);
  }, [active?.presentation_id]);

  const transcript: TutorMessage[] = active?.messages ?? [];
  const transcriptRef = useRenderLatex<HTMLDivElement>([transcript, streaming?.assistantText]);

  // Grows with the typed message (up to a cap, beyond which it scrolls) rather than staying a fixed
  // height -- resets back to its minimum height once the message is sent/cleared.
  useEffect(() => {
    const el = messageInputRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
  }, [message]);

  async function sendMessage() {
    if (!active) return;
    const trimmed = message.trim();
    if (!trimmed && pendingAttachments.length === 0) return;
    const succeeded = await send(active.presentation_id, trimmed, pendingAttachments);
    if (succeeded) {
      setMessage("");
      setPendingAttachments([]);
    }
  }

  return (
    <Card>
      <CardHeader className="flex-row items-center justify-between">
        <CardTitle>Active Questions</CardTitle>
        <div className="flex items-center gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={!active || chatClosed || transcript.length === 0 || finishPresentation.isPending}
          onClick={() => {
            if (!active) return;
            finishPresentation.mutate(active.presentation_id);
          }}
          data-testid="finish-concept-button"
        >
          {finishPresentation.isPending ? "Grading…" : "Finish Concept"}
        </Button>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={!active || Boolean(active.roam_node_id) || startEditChat.isPending}
          title={active?.roam_node_id ? "Promoted to org-roam -- edit it in your org-roam notes instead." : undefined}
          onClick={() => {
            if (!active) return;
            // No manual navigation needed -- starting an edit chat makes App's lock-screen check
            // pick it up and switch the whole app over automatically.
            startEditChat.mutate({ conceptId: active.concept_id, presentationId: active.presentation_id });
          }}
          data-testid="edit-concept-button"
        >
          Edit Concept
        </Button>
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="space-y-1" data-testid="presentation-list">
          {presentations.map((presentation, index) => (
            <button
              key={presentation.presentation_id}
              type="button"
              onClick={() => focusPresentation.mutate(presentation.presentation_id)}
              className="flex w-full items-center gap-2 rounded-md border border-[hsl(var(--border))] px-3 py-2 text-left text-sm hover:bg-[hsl(var(--accent))]"
              data-testid="presentation-item"
            >
              <span
                className={`h-3 w-3 flex-shrink-0 rounded-full ${
                  presentation.tutor_state === "completed"
                    ? "bg-[hsl(var(--grade-good))]"
                    : presentation.tutor_state === "running"
                      ? "animate-pulse bg-[hsl(var(--grade-hard))]"
                      : "bg-transparent"
                }`}
              />
              <span className="min-w-0 flex-1 truncate">
                {index + 1}. {presentation.concept_title} ({presentation.status})
              </span>
              {presentation.live_grade && (
                <GradeBadge
                  label={presentation.live_grade.label}
                  title="Tutor's tentative live grade -- not the final scheduling decision."
                />
              )}
            </button>
          ))}
        </div>

        <div
          ref={transcriptRef}
          className="max-h-80 space-y-2 overflow-y-auto rounded-md border border-[hsl(var(--border))] p-3"
          data-testid="tutor-transcript"
        >
          {transcript.map((entry) => (
            <ChatMessage
              key={entry.message_id}
              role={entry.role === "assistant" ? "tutor" : "you"}
              body={entry.content}
              attachments={entry.attachments}
            />
          ))}
          {streaming && (
            <>
              <ChatMessage role="you" body={streaming.userText} />
              <ChatMessage
                role="tutor"
                body={streaming.assistantText}
                thinking={streaming.started && !streaming.assistantText}
              />
            </>
          )}
        </div>

        {!chatClosed && (
          <form
            ref={composerRef}
            className="space-y-2"
            onSubmit={async (event) => {
              event.preventDefault();
              await sendMessage();
            }}
          >
            {pendingAttachments.length > 0 && (
              <div className="flex flex-wrap gap-2" data-testid="tutor-pending-attachments">
                {pendingAttachments.map((attachment, index) => (
                  <div
                    key={index}
                    className="flex items-center gap-2 text-xs text-[hsl(var(--muted-foreground))]"
                    data-testid={attachment.media_type.startsWith("image/") ? "tutor-pending-image" : "tutor-pending-pdf"}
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
            {/* Enter inserts a newline; only the Send button sends. The buttons are stacked in a
                column to the right so the message box gets the rest of the width. */}
            <div className="flex items-end gap-2">
              <Textarea
                ref={messageInputRef}
                value={message}
                onChange={(event) => setMessage(event.target.value)}
                placeholder="Ask about the active question, or attach a screenshot/PDF"
                rows={1}
                className="max-h-[200px] min-h-[7.75rem] min-w-0 flex-1 resize-none overflow-y-auto py-2"
                autoComplete="off"
                disabled={!active || sending}
                data-testid="tutor-message-input"
              />
              <div className="flex flex-col gap-2">
                <AttachButtons
                  disabled={!active || sending}
                  testIdPrefix="tutor"
                  onFiles={async (files) => {
                    try {
                      const read = await Promise.all(files.map((file) => readAttachment(file)));
                      setPendingAttachments((prev) => [...prev, ...read].slice(0, MAX_ATTACHMENTS_PER_MESSAGE));
                    } catch (error) {
                      showError(error);
                    }
                  }}
                />
                <Button type="submit" disabled={!active || sending} data-testid="tutor-send-button">
                  Send
                </Button>
              </div>
            </div>
          </form>
        )}
      </CardContent>
    </Card>
  );
}

function ChatMessage({
  role,
  body,
  attachments,
  thinking,
}: {
  role: "you" | "tutor";
  body: string;
  attachments?: AttachmentRef[];
  thinking?: boolean;
}) {
  return (
    <div className="text-sm" data-testid="chat-message">
      <span className="mr-2 font-semibold uppercase text-[hsl(var(--muted-foreground))]">{role}</span>
      {thinking ? (
        <ThinkingDots />
      ) : (
        <Markdown text={body} className="prose-trainer break-words" data-testid="chat-message-body" />
      )}
      {attachments?.map((attachment) =>
        attachment.media_type.startsWith("image/") ? (
          <img
            key={attachment.path}
            src={`/api/${attachment.path}`}
            alt="Attached"
            className="mt-1 max-h-48 rounded border border-[hsl(var(--border))]"
            data-testid="chat-message-image"
          />
        ) : (
          <a
            key={attachment.path}
            href={`/api/${attachment.path}`}
            target="_blank"
            rel="noreferrer"
            className="mt-1 block text-[hsl(var(--primary))] underline"
            data-testid="chat-message-pdf"
          >
            📄 {attachment.filename ?? "attachment.pdf"}
          </a>
        ),
      )}
    </div>
  );
}
