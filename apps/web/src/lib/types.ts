export interface Deck {
  deck_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  source_revision: string | null;
  active_question_count: number;
  // Cards Review would put in front of the user right now (list_decks's _due_count).
  due_count: number;
}

export interface Concept {
  concept_id: string;
  // Null means the concept isn't assigned to any deck -- it won't be scheduled for review until
  // assigned.
  deck_id: string | null;
  title: string;
  markdown: string;
  created_at: string;
  updated_at: string;
  source_revision: string | null;
  archived: number;
  roam_node_id: string | null;
  // 1 while a promote/edit's Dropbox write is still owed and being retried; always 0 once
  // roam_node_id is null. Only meaningful alongside roam_node_id -- see ConceptDetailView.
  roam_dropbox_sync_pending: number;
  // Only present on the global concepts list (joined server-side); absent elsewhere.
  deck_title?: string | null;
}

export interface TutorGrade {
  grade_id: string;
  presentation_id: string;
  session_id: string;
  concept_id: string;
  question_id: string;
  tutor_job_id: string | null;
  rating: number;
  label: "Again" | "Hard" | "Good" | "Easy";
  rationale_markdown: string;
  created_at: string;
  provenance: Record<string, unknown>;
}

// A stored attachment ref -- enough to render it (an <img> for an image, a link for a PDF) via
// the asset-serving route. Does not carry the bytes themselves; see Attachment for that.
export interface AttachmentRef {
  path: string;
  media_type: string;
  filename: string | null;
}

export interface TutorMessage {
  message_id: string;
  presentation_id: string | null;
  session_id: string;
  question_id: string;
  role: "user" | "assistant";
  content: string;
  created_at: string;
  provenance: Record<string, unknown>;
  attachments: AttachmentRef[];
}

// A newly-picked, not-yet-uploaded attachment (image or PDF) -- the bytes are sent inline with
// the chat message that attaches it.
export interface Attachment {
  media_type: string;
  data_base64: string;
  filename: string;
}

export interface AssetRef {
  path: string;
  media_type: string;
}

export interface ConceptChatMessage {
  message_id: string;
  chat_id: string;
  role: "user" | "assistant";
  content: string;
  attachments: AttachmentRef[];
  created_at: string;
  provenance: Record<string, unknown>;
}

export interface ConceptChat {
  chat_id: string;
  deck_id: string | null;
  status: "active" | "archived";
  concept_id: string | null;
  editing_concept_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface ConceptDraft {
  schema: string;
  title: string;
  markdown: string;
  provenance: Record<string, unknown>;
}

export interface TutorJob {
  job_id: string;
  status: "running" | "completed" | "failed";
  error: string | null;
}

export interface PresentationItem {
  presentation_id: string;
  concept_id: string;
  concept_title: string;
  roam_node_id: string | null;
  question_id: string;
  user_question_markdown: string;
  source: "ordinary" | "retry";
  status: "presented" | "answer_revealed" | "manual_rated" | "assessed";
  answer_revealed: boolean;
  messages: TutorMessage[];
  tutor_job: TutorJob | null;
  tutor_state: "idle" | "running" | "completed" | "failed";
  live_grade: TutorGrade | null;
  hidden_reference_answer?: string;
}

export interface QueueCounts {
  ordinary: number;
  retries: number;
  has_current: boolean;
}

export interface Session {
  session_id: string;
  deck_id: string;
  status: "active" | "completed" | "stopped";
  created_at: string;
  updated_at: string;
  queue_counts: QueueCounts;
  active_item: PresentationItem | null;
  presentations: PresentationItem[];
  // A finished session's background grading, counted in concepts.
  grading?: SessionGrading;
}

export interface SessionGrading {
  pending: number;
  graded: number;
  ungraded: number; // too thin to grade -- due again
}

export interface Assessment {
  schema: string;
  assessment_id: string;
  attempt_id: string;
  concept_id: string;
  question_id: string;
  assessed_at: string;
  user_feedback_markdown: string;
  diagnosis: { demonstrated: string[]; gaps: string[]; next_focus: string };
  confidence: number;
  scheduling_signal: { contract: string; rating: number; label: string };
  provenance: Record<string, unknown>;
}

export type RatingLabel = "Again" | "Hard" | "Good" | "Easy";

export interface RoamNode {
  node_id: string;
  title: string;
  file_path: string;
  content_hash: string;
  markdown: string;
  created_at: string;
  updated_at: string;
}

export interface RoamGraphNode {
  node_id: string;
  title: string;
}

export interface RoamGraphEdge {
  from: string;
  to: string;
}

export interface RoamGraph {
  nodes: RoamGraphNode[];
  edges: RoamGraphEdge[];
}
