import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Markdown } from "@/components/Markdown";
import { RoamViewer } from "@/components/RoamViewer";
import { useConceptDetail, usePromoteConceptToRoamNode, useUpdateConcept } from "@/hooks/useConcepts";
import { useOnlineStatus } from "@/hooks/useOnlineStatus";
import { useRenderLatex } from "@/hooks/useRenderLatex";
import { formatDate } from "@/lib/format";
import * as api from "@/lib/api";

interface ConceptDetailViewProps {
  conceptId: string;
  onBack: () => void;
}

// A read-only lookup of one concept's full text, reached by clicking it in any concept list (the
// per-deck list in ConceptPanel, or the global All Concepts page) -- lets the user check what a
// concept is about before deciding whether to open/promote it in Roam, without losing their place
// in the list they came from (the caller keeps that list mounted-but-hidden rather than this
// component owning any navigation).
//
// Offline editing lives here, not in ConceptPanel's usual manual/chat form: that form's edit path
// is gated by starting a concept-edit chat, which needs the server to even open.
// A non-org concept can be edited inline here instead, bypassing the chat entirely -- an org-backed
// concept stays read-only exactly as it is online, since that lock isn't an
// online-only restriction.
export function ConceptDetailView({ conceptId, onBack }: ConceptDetailViewProps) {
  const { data: concept } = useConceptDetail(conceptId);
  const promote = usePromoteConceptToRoamNode();
  const online = useOnlineStatus();
  const updateConcept = useUpdateConcept(conceptId);
  const { data: health } = useQuery({ queryKey: ["health"], queryFn: api.getHealth, retry: false });
  const [roamViewerNodeId, setRoamViewerNodeId] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [draftTitle, setDraftTitle] = useState("");
  const [draftMarkdown, setDraftMarkdown] = useState("");
  const markdownRef = useRenderLatex<HTMLDivElement>([concept?.markdown]);

  useEffect(() => {
    setEditing(false);
  }, [conceptId]);

  return (
    <Card data-testid="concept-detail-view">
      <CardHeader className="flex-row items-center justify-between gap-2">
        <CardTitle data-testid="concept-detail-title">{concept?.title ?? "Loading…"}</CardTitle>
        <Button variant="outline" size="sm" onClick={onBack} data-testid="concept-detail-back-button">
          Back
        </Button>
      </CardHeader>
      {concept && (
        <CardContent className="space-y-3">
          <p className="text-xs text-[hsl(var(--muted-foreground))]" data-testid="concept-detail-meta">
            {concept.deck_id ? concept.deck_title : "No deck -- not scheduled for review"} -- last modified{" "}
            {formatDate(concept.updated_at)}
          </p>
          {editing ? (
            <div className="space-y-2" data-testid="concept-detail-offline-edit-form">
              <Input
                value={draftTitle}
                onChange={(event) => setDraftTitle(event.target.value)}
                placeholder="Concept title"
                autoComplete="off"
                data-testid="concept-detail-offline-edit-title"
              />
              <Textarea
                value={draftMarkdown}
                onChange={(event) => setDraftMarkdown(event.target.value)}
                rows={10}
                placeholder="Markdown note"
                data-testid="concept-detail-offline-edit-markdown"
              />
              <div className="flex gap-2">
                <Button
                  size="sm"
                  disabled={updateConcept.isPending || !draftTitle.trim() || !draftMarkdown.trim()}
                  onClick={() =>
                    updateConcept.mutate(
                      { title: draftTitle.trim(), markdown: draftMarkdown },
                      { onSuccess: () => setEditing(false) },
                    )
                  }
                  data-testid="concept-detail-offline-edit-save"
                >
                  Save
                </Button>
                <Button variant="outline" size="sm" onClick={() => setEditing(false)} data-testid="concept-detail-offline-edit-cancel">
                  Cancel
                </Button>
              </div>
            </div>
          ) : (
            <div ref={markdownRef} className="text-sm" data-testid="concept-detail-markdown">
              <Markdown text={concept.markdown} className="prose-trainer break-words" />
            </div>
          )}
          <div className="flex flex-wrap items-center gap-2">
            {!online && !concept.roam_node_id && !editing && (
              <Button
                variant="secondary"
                size="sm"
                onClick={() => {
                  setDraftTitle(concept.title);
                  setDraftMarkdown(concept.markdown);
                  setEditing(true);
                }}
                data-testid="concept-detail-edit-offline-button"
              >
                Edit offline
              </Button>
            )}
            {concept.roam_node_id ? (
              <>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => setRoamViewerNodeId(concept.roam_node_id)}
                  data-testid="concept-detail-open-in-roam-button"
                >
                  Open in Roam
                </Button>
                <p className="w-full text-xs text-[hsl(var(--muted-foreground))]" data-testid="concept-detail-roam-sync-status">
                  {concept.roam_dropbox_sync_pending
                    ? "Syncing to Roam -- editing is disabled until this finishes."
                    : "Editing is disabled -- this concept was promoted to org. Edit it in your org-roam notes instead."}
                </p>
              </>
            ) : (
              <Button
                variant="secondary"
                size="sm"
                disabled={promote.isPending || !health?.dropbox_configured}
                title={
                  health?.dropbox_configured
                    ? undefined
                    : "Set up TRAINER_DROPBOX_* (see Optional integrations in the README) first -- promoting with no Dropbox connection would lock this concept's editing with nowhere else to edit it."
                }
                onClick={() => promote.mutate(concept.concept_id)}
                data-testid="concept-detail-promote-button"
              >
                Promote to Roam
              </Button>
            )}
          </div>
        </CardContent>
      )}
      {roamViewerNodeId && (
        <RoamViewer key={roamViewerNodeId} nodeId={roamViewerNodeId} onClose={() => setRoamViewerNodeId(null)} />
      )}
    </Card>
  );
}
