import { useEffect, useRef, useState } from "react";
import type { ChangeEvent } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { ConceptChatPanel } from "@/components/ConceptChatPanel";
import { ConceptDetailView } from "@/components/ConceptDetailView";
import { Markdown } from "@/components/Markdown";
import { RoamViewer } from "@/components/RoamViewer";
import { filesWithExtension } from "@/lib/conceptImport";
import { formatDate } from "@/lib/format";
import type { AssetRef } from "@/lib/types";
import { useRenderLatex } from "@/hooks/useRenderLatex";
import { useConcludeConceptChat, useCurrentConceptChat } from "@/hooks/useConceptChat";
import {
  useConceptDetail,
  useCreateConcept,
  useDeckDetail,
  useImportConceptFiles,
  useSyncRoamNodes,
  useUpdateConcept,
} from "@/hooks/useConcepts";
import { useDecks } from "@/hooks/useDecks";
import { useAppState } from "@/state/AppStateContext";
import { useErrorHandler } from "@/state/ErrorContext";

// Org-roam notes are no longer convertible to concepts from here
// -- the All Cards page's deck-assign dropdown is now the only path, so the
// .org file stays the single source of truth with no independently-maintained .md copy. This is
// a deliberate guardrail, not a validation error, so it's surfaced the same way as one (showError)
// rather than inventing a separate "info" popup for a single message.
const ORG_IMPORT_BLOCKED_MESSAGE =
  "Org-roam notes can't be created as concepts here. Go to the All Cards page and assign a deck to the note instead -- that's what turns it into a concept, with the .org file staying the single source of truth.";

export function ConceptPanel() {
  const { data: decks = [] } = useDecks();
  const { selectedDeckId } = useAppState();
  // Mirrors the globally selected deck (used by Review) by default, so the common "create a deck,
  // then add concepts to it" flow keeps working without an extra step. Picking a different deck
  // from the dropdown below breaks the mirror -- the user's explicit choice for Concepts sticks
  // even if the Review selection changes elsewhere -- until that picked deck no longer exists, at
  // which point it resumes following the global selection.
  const [targetDeckId, setTargetDeckId] = useState<string | null>(null);
  const manualPickRef = useRef(false);

  useEffect(() => {
    const stillValid = Boolean(targetDeckId) && decks.some((deck) => deck.deck_id === targetDeckId);
    if (stillValid && manualPickRef.current) return;
    if (!stillValid) manualPickRef.current = false;
    if (!manualPickRef.current) {
      setTargetDeckId(selectedDeckId ?? decks[0]?.deck_id ?? null);
    }
  }, [decks, selectedDeckId, targetDeckId]);

  function pickDeck(event: ChangeEvent<HTMLSelectElement>) {
    manualPickRef.current = true;
    setTargetDeckId(event.target.value || null);
  }

  const { data } = useDeckDetail(targetDeckId);
  const createConcept = useCreateConcept(targetDeckId);
  // The current chat is the sole source of truth for "am I editing a concept, and which one"
  // -- not local state, so this survives a reload or a full app quit/reopen.
  const { data: current } = useCurrentConceptChat();
  const chat = current?.chat ?? null;
  const editingConceptId = chat?.editing_concept_id ?? null;
  const { data: editingConcept } = useConceptDetail(editingConceptId);
  const updateConcept = useUpdateConcept(editingConceptId);
  const concludeChat = useConcludeConceptChat();
  const importFiles = useImportConceptFiles(targetDeckId);
  const syncRoamNodes = useSyncRoamNodes();
  const { showError } = useErrorHandler();

  const [mode, setMode] = useState<"manual" | "chat">("manual");
  const [title, setTitle] = useState("");
  const [markdown, setMarkdown] = useState("");
  const [pendingAttachments, setPendingAttachments] = useState<AssetRef[]>([]);
  const [extension, setExtension] = useState("org");
  const [roamViewerNodeId, setRoamViewerNodeId] = useState<string | null>(null);
  const [importStatus, setImportStatus] = useState("");
  const [confirmingDiscard, setConfirmingDiscard] = useState(false);
  // Which concept's detail view is currently open (if any), and which one the user last opened --
  // the latter stays set after Back so the list can highlight where they came from.
  const [openConceptId, setOpenConceptId] = useState<string | null>(null);
  const [lastOpenedConceptId, setLastOpenedConceptId] = useState<string | null>(null);
  const markdownPreviewRef = useRenderLatex<HTMLDivElement>([markdown]);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const folderInputRef = useRef<HTMLInputElement>(null);

  // Populates the Manual-tab fields from the concept being edited -- including on a fresh page
  // load, since editingConceptId now comes from the server, not a one-shot signal that only fired
  // once, in the same session, right after clicking "Edit Concept".
  useEffect(() => {
    if (!editingConcept) return;
    setTitle(editingConcept.title);
    setMarkdown(editingConcept.markdown);
    setMode("chat");
  }, [editingConcept]);

  function resetDraftFields() {
    setTitle("");
    setMarkdown("");
    setPendingAttachments([]);
  }

  async function discardCurrentChat() {
    if (chat) {
      try {
        await concludeChat.mutateAsync({ chatId: chat.chat_id, reason: "discarded", conceptId: null });
      } catch {
        // Already surfaced via the mutation's own onError -- don't reset the draft or hide the
        // confirm popup, since the discard didn't actually happen.
        return;
      }
    }
    resetDraftFields();
    setConfirmingDiscard(false);
  }

  const concepts = data?.concepts ?? [];
  const importing = importFiles.isPending;
  // Editing an existing concept ignores the deck picker entirely (an update never moves decks), so
  // it doesn't need a deck selected to be saveable the way a brand-new concept does.
  const canSave =
    (Boolean(editingConceptId) || Boolean(targetDeckId)) && title.trim().length > 0 && markdown.trim().length > 0 && !importing;
  const hasDraftToDiscard = Boolean(chat) || Boolean(title) || Boolean(markdown) || pendingAttachments.length > 0;

  async function handleFilesSelected(fileList: FileList | null, fromFolder: boolean) {
    if (!fileList || fileList.length === 0) return;
    if (fromFolder) {
      // Independent of concept conversion below (including its own extension/title validation) --
      // every .org file anywhere under the folder gets indexed for the roam graph, silently, so a
      // folder full of unrelated note formats doesn't block or alarm the user over this step.
      // Snapshotted into a plain array rather than handed the live FileList: this mutation reads
      // file contents asynchronously, and a synchronous throw+catch+finally below (the org-import
      // block) resets the input's value before that read happens otherwise -- clearing the same
      // underlying FileList out from under it, since the two share identity.
      syncRoamNodes.mutate(Array.from(fileList));
    }
    try {
      if (!targetDeckId) throw new Error("Select or create a deck first");
      let files = Array.from(fileList);
      if (fromFolder) {
        if (extension.trim().replace(/^\*?\./, "").toLowerCase() === "org") {
          throw new Error(ORG_IMPORT_BLOCKED_MESSAGE);
        }
        files = filesWithExtension(files, extension);
        if (files.length === 0) {
          throw new Error("No matching files in the selected folder (subfolders are excluded).");
        }
      } else if (files.some((file) => file.name.toLowerCase().endsWith(".org"))) {
        throw new Error(ORG_IMPORT_BLOCKED_MESSAGE);
      }
      setImportStatus(`Importing ${files.length} file(s)…`);
      const result = await importFiles.mutateAsync({ files, enteredTitle: title });
      setImportStatus(`${result.saved} of ${files.length} concepts imported; question generation queued.`);
      if (result.errors.length) {
        showError(new Error(result.errors.join("\n")));
      } else {
        setTitle("");
        setMarkdown("");
      }
    } catch (error) {
      setImportStatus((error as Error).message || String(error));
      showError(error);
    } finally {
      if (fileInputRef.current) fileInputRef.current.value = "";
      if (folderInputRef.current) folderInputRef.current.value = "";
    }
  }

  if (decks.length === 0) {
    return (
      <Card>
        <CardHeader>
          <CardTitle>Concept</CardTitle>
        </CardHeader>
        <CardContent>
          <p className="text-sm text-[hsl(var(--muted-foreground))]" data-testid="concept-no-decks">
            Create a deck first -- concepts need somewhere to go.
          </p>
        </CardContent>
      </Card>
    );
  }

  return (
    <Card>
      <CardHeader className="flex-col items-start gap-2 sm:flex-row sm:items-center">
        <div className="flex flex-wrap items-center gap-2">
          <CardTitle>{editingConceptId ? "Editing Concept" : "Concept"}</CardTitle>
          <Button
            variant={mode === "manual" ? "default" : "secondary"}
            size="sm"
            onClick={() => setMode("manual")}
            data-testid="concept-mode-manual-button"
          >
            Manual
          </Button>
          {!editingConceptId && (
            <>
              <Button
                variant="secondary"
                size="sm"
                onClick={() => {
                  setMode("manual");
                  fileInputRef.current?.click();
                }}
                disabled={importing}
                data-testid="concept-file-button"
              >
                From Files
              </Button>
            </>
          )}
          <Button
            variant={mode === "chat" ? "default" : "secondary"}
            size="sm"
            onClick={() => setMode("chat")}
            data-testid="concept-mode-chat-button"
          >
            Chat
          </Button>
          <Button
            variant="ghost"
            size="sm"
            disabled={!hasDraftToDiscard}
            onClick={() => setConfirmingDiscard(true)}
            data-testid="concept-discard-button"
          >
            {editingConceptId ? "Discard edits" : "Discard draft"}
          </Button>
          {confirmingDiscard && (
            <div
              className="flex items-center gap-2 rounded-md border border-[hsl(var(--border))] bg-[hsl(var(--accent))] px-2 py-1 text-sm"
              data-testid="concept-discard-confirm"
            >
              <span>{editingConceptId ? "Discard edits?" : "Discard draft?"}</span>
              <Button
                type="button"
                variant="destructive"
                size="sm"
                onClick={discardCurrentChat}
                disabled={concludeChat.isPending}
                data-testid="concept-discard-confirm-button"
              >
                {editingConceptId ? "Discard edits" : "Discard draft"}
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => setConfirmingDiscard(false)}
                data-testid="concept-discard-cancel-button"
              >
                Cancel
              </Button>
            </div>
          )}
          {!editingConceptId && (
            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept=".org,.txt,.md,.markdown,text/*"
              className="hidden"
              onChange={(event) => handleFilesSelected(event.target.files, false)}
              data-testid="concept-file-input"
            />
          )}
        </div>
        {!editingConceptId && (
          <label className="flex w-full min-w-0 items-center gap-2 overflow-hidden text-sm sm:w-auto">
            <span className="flex-shrink-0 text-[hsl(var(--muted-foreground))]">Deck</span>
            <select
              value={targetDeckId ?? ""}
              onChange={pickDeck}
              // WebKit sizes a native <select> to its widest option's intrinsic content width and
              // reports that size through to ancestors' scrollWidth even once flexbox has visually
              // clipped it to max-width -- so an unbroken long deck title (no spaces to wrap on)
              // blows out the page's scroll width at narrow viewports unless a hidden-overflow
              // ancestor (the label above) stops that intrinsic size from propagating further up.
              className="h-9 max-w-[10rem] min-w-0 flex-1 rounded-md border border-[hsl(var(--border))] bg-[hsl(var(--background))] px-2 text-sm sm:max-w-[14rem] sm:flex-none"
              data-testid="concept-deck-select"
            >
              {decks.length === 0 && <option value="">No decks yet</option>}
              {decks.map((deck) => (
                <option key={deck.deck_id} value={deck.deck_id}>
                  {deck.title}
                </option>
              ))}
            </select>
          </label>
        )}
      </CardHeader>
      <CardContent className="space-y-3">
        {/* Stays mounted (just hidden) rather than unmounted on mode switch, so its own in-progress
            state -- the typed-but-unsent message, a picked-but-unsent image -- isn't lost when the
            user flips back to Manual and returns. */}
        <div className={mode === "chat" ? "" : "hidden"}>
          <ConceptChatPanel
            currentDraft={{ title, markdown }}
            onDraftReady={(draft) => {
              setTitle(draft.title);
              setMarkdown(draft.markdown);
              setPendingAttachments(draft.attachments);
              setMode("manual");
            }}
          />
        </div>
        {mode === "manual" && (
        <>
        {!editingConceptId && (
        <div className="flex flex-wrap items-end gap-2">
          <label className="flex flex-col gap-1 text-sm">
            File extension
            <Input
              value={extension}
              onChange={(event) => setExtension(event.target.value)}
              placeholder="e.g. org or .md"
              autoComplete="off"
              className="w-40"
              disabled={importing}
              data-testid="concept-extension-input"
            />
          </label>
          <Button
            variant="secondary"
            disabled={importing}
            onClick={() => {
              try {
                filesWithExtension([], extension);
                folderInputRef.current?.click();
              } catch (error) {
                showError(error);
              }
            }}
            data-testid="concept-folder-button"
          >
            Choose Folder
          </Button>
          <input
            ref={folderInputRef}
            type="file"
            // @ts-expect-error non-standard attribute, widely supported for folder selection
            webkitdirectory=""
            multiple
            className="hidden"
            onChange={(event) => handleFilesSelected(event.target.files, true)}
            data-testid="concept-folder-input"
          />
        </div>
        )}
        {!editingConceptId && (
        <p className="text-sm text-[hsl(var(--muted-foreground))]">
          Files import immediately. Folder import includes matching files in that folder only. An optional title
          below overrides each file's title.
        </p>
        )}
        {importStatus && (
          <p role="status" className="text-sm text-[hsl(var(--muted-foreground))]" data-testid="concept-import-status">
            {importStatus}
          </p>
        )}
        {pendingAttachments.length > 0 && (
          <p className="text-sm text-[hsl(var(--muted-foreground))]" data-testid="concept-pending-attachments">
            {pendingAttachments.length} attachment{pendingAttachments.length > 1 ? "s" : ""} from the chat will be
            attached when you save.
          </p>
        )}
        {editingConceptId && (
          <p className="text-sm text-[hsl(var(--muted-foreground))]" data-testid="concept-editing-indicator">
            Editing an existing concept -- saving updates it in place rather than creating a new one.
          </p>
        )}
        <form
          className="space-y-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (!canSave) return;
            // .mutate() + onSuccess, not a raw-awaited .mutateAsync(), so a failed save (shown via
            // the mutation's own onError) never becomes an unhandled promise rejection here.
            const onSuccess = (saved: { concept_id: string }) => {
              if (chat) {
                concludeChat.mutate({ chatId: chat.chat_id, reason: "saved", conceptId: saved.concept_id });
              }
              resetDraftFields();
            };
            if (editingConceptId) {
              updateConcept.mutate({ title: title.trim(), markdown, attachments: pendingAttachments }, { onSuccess });
            } else {
              createConcept.mutate({ title: title.trim(), markdown, attachments: pendingAttachments }, { onSuccess });
            }
          }}
        >
          <Input
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            placeholder="Concept title"
            autoComplete="off"
            disabled={importing}
            data-testid="concept-title-input"
          />
          <div className="grid gap-2 md:grid-cols-2">
            <Textarea
              value={markdown}
              onChange={(event) => setMarkdown(event.target.value)}
              rows={7}
              placeholder="Markdown note"
              disabled={importing}
              data-testid="concept-markdown-input"
            />
            {/* Rendered live (including LaTeX) so a concept drafted from chat -- which often carries
                math notation -- can be checked for correct rendering before it's saved. */}
            <div
              className="max-h-[14.5rem] overflow-y-auto rounded-md border border-[hsl(var(--border))] p-3 text-sm"
              data-testid="concept-markdown-preview"
            >
              {markdown.trim() ? (
                <Markdown ref={markdownPreviewRef} text={markdown} className="prose-trainer break-words" />
              ) : (
                <p className="text-[hsl(var(--muted-foreground))]">Preview appears here as you type.</p>
              )}
            </div>
          </div>
          <Button type="submit" disabled={!canSave} data-testid="concept-save-button">
            {editingConceptId ? "Save Changes" : "Save Concept"}
          </Button>
        </form>
        </>
        )}
        {!editingConceptId && (
        <>
        {/* Hidden (not unmounted) rather than swapped out, so the list's scroll position survives a
            round trip into a concept's detail view and back. */}
        <div className={openConceptId ? "hidden" : "space-y-2"} data-testid="concept-list">
          {concepts.map((concept) => (
            <div
              key={concept.concept_id}
              className={`cursor-pointer rounded-md border p-3 ${
                concept.concept_id === lastOpenedConceptId
                  ? "border-[hsl(var(--primary))] bg-[hsl(var(--accent))]"
                  : "border-[hsl(var(--border))]"
              }`}
              onClick={() => {
                setLastOpenedConceptId(concept.concept_id);
                setOpenConceptId(concept.concept_id);
              }}
              data-testid="concept-item"
            >
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0 break-words font-medium" data-testid="concept-item-title">
                  {concept.title}
                </div>
                {concept.roam_node_id && (
                  <Button
                    variant="secondary"
                    size="sm"
                    className="flex-shrink-0"
                    onClick={(event) => {
                      event.stopPropagation();
                      setRoamViewerNodeId(concept.roam_node_id);
                    }}
                    data-testid="concept-open-in-roam-button"
                  >
                    Open in Roam
                  </Button>
                )}
              </div>
              <div className="text-xs text-[hsl(var(--muted-foreground))]">{concept.concept_id}</div>
              <div className="text-xs text-[hsl(var(--muted-foreground))]">
                Last modified {formatDate(concept.updated_at)}
              </div>
            </div>
          ))}
        </div>
        {openConceptId && (
          <ConceptDetailView
            conceptId={openConceptId}
            onBack={() => setOpenConceptId(null)}
          />
        )}
        </>
        )}
      </CardContent>
      {roamViewerNodeId && (
        <RoamViewer key={roamViewerNodeId} nodeId={roamViewerNodeId} onClose={() => setRoamViewerNodeId(null)} />
      )}
    </Card>
  );
}
