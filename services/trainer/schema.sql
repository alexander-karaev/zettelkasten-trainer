CREATE TABLE IF NOT EXISTS decks (
  deck_id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  source_revision TEXT
);

CREATE TABLE IF NOT EXISTS concepts (
  concept_id TEXT PRIMARY KEY,
  -- NULL means "not assigned to any deck yet" -- such a concept is never scheduled for review
  -- (nothing joins it into a deck's queue) until assign_concept_to_deck gives it one.
  deck_id TEXT,
  title TEXT NOT NULL,
  markdown TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  source_revision TEXT,
  archived INTEGER NOT NULL DEFAULT 0,
  -- Denormalized read-path convenience (the concept's own source roam node, if any) -- the
  -- authoritative dependency list the invalidation logic actually queries is
  -- concept_roam_dependencies below, which can hold more than this one id in principle.
  roam_node_id TEXT,
  -- Set when a direct Dropbox write (promote or edit) fails and the worker needs to retry it on
  -- its normal cycle -- not a batch, just "does this one concept need a retry."
  roam_dropbox_sync_pending INTEGER NOT NULL DEFAULT 0,
  FOREIGN KEY(deck_id) REFERENCES decks(deck_id)
);

CREATE TABLE IF NOT EXISTS prepared_questions (
  question_id TEXT PRIMARY KEY,
  concept_id TEXT NOT NULL,
  user_question_markdown TEXT NOT NULL,
  hidden_reference_answer TEXT NOT NULL,
  hidden_rubric TEXT NOT NULL,
  tested_aspect TEXT NOT NULL,
  variation_type TEXT NOT NULL,
  source_revision TEXT,
  state TEXT NOT NULL CHECK (state IN ('active', 'stale', 'retired')),
  retry_enqueued_at TEXT,
  created_at TEXT NOT NULL,
  retired_at TEXT,
  provenance_json TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  FOREIGN KEY(concept_id) REFERENCES concepts(concept_id)
);

CREATE TABLE IF NOT EXISTS review_sessions (
  session_id TEXT PRIMARY KEY,
  deck_id TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('active', 'completed', 'stopped')),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  focused_presentation_id TEXT,
  queue_state_json TEXT NOT NULL,
  FOREIGN KEY(deck_id) REFERENCES decks(deck_id)
);

CREATE TABLE IF NOT EXISTS review_presentations (
  presentation_id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  concept_id TEXT NOT NULL,
  question_id TEXT NOT NULL,
  source TEXT NOT NULL CHECK (source IN ('ordinary', 'retry')),
  status TEXT NOT NULL CHECK (status IN ('presented', 'answer_revealed', 'manual_rated', 'assessed')),
  shown_at TEXT NOT NULL,
  answer_revealed_at TEXT,
  closed_at TEXT,
  FOREIGN KEY(session_id) REFERENCES review_sessions(session_id),
  FOREIGN KEY(concept_id) REFERENCES concepts(concept_id),
  FOREIGN KEY(question_id) REFERENCES prepared_questions(question_id)
);

CREATE TABLE IF NOT EXISTS review_attempts (
  attempt_id TEXT PRIMARY KEY,
  presentation_id TEXT,
  session_id TEXT NOT NULL,
  concept_id TEXT NOT NULL,
  question_id TEXT NOT NULL,
  idempotency_key TEXT,
  attempt_number INTEGER NOT NULL,
  answer_markdown TEXT NOT NULL,
  submitted_at TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('pending', 'assessed', 'assessment_failed')),
  FOREIGN KEY(presentation_id) REFERENCES review_presentations(presentation_id),
  FOREIGN KEY(session_id) REFERENCES review_sessions(session_id),
  FOREIGN KEY(concept_id) REFERENCES concepts(concept_id),
  FOREIGN KEY(question_id) REFERENCES prepared_questions(question_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS review_attempts_idempotency_key_unique
ON review_attempts(idempotency_key)
WHERE idempotency_key IS NOT NULL;

-- Links every presentation folded into one holistic (multi-presentation) attempt.
CREATE TABLE IF NOT EXISTS review_attempt_presentations (
  attempt_id TEXT NOT NULL,
  presentation_id TEXT NOT NULL,
  PRIMARY KEY(attempt_id, presentation_id),
  FOREIGN KEY(attempt_id) REFERENCES review_attempts(attempt_id),
  FOREIGN KEY(presentation_id) REFERENCES review_presentations(presentation_id)
);

CREATE TABLE IF NOT EXISTS assessments (
  assessment_id TEXT PRIMARY KEY,
  attempt_id TEXT NOT NULL UNIQUE,
  concept_id TEXT NOT NULL,
  question_id TEXT NOT NULL,
  assessed_at TEXT NOT NULL,
  user_feedback_markdown TEXT NOT NULL,
  diagnosis_json TEXT NOT NULL,
  confidence REAL NOT NULL,
  scheduling_signal_json TEXT NOT NULL,
  provenance_json TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  FOREIGN KEY(attempt_id) REFERENCES review_attempts(attempt_id)
);

CREATE TABLE IF NOT EXISTS schedule_decisions (
  decision_id TEXT PRIMARY KEY,
  assessment_id TEXT NOT NULL UNIQUE,
  concept_id TEXT NOT NULL,
  scheduler TEXT NOT NULL,
  scheduler_config_revision TEXT NOT NULL,
  previous_state_json TEXT NOT NULL,
  next_state_json TEXT NOT NULL,
  next_due_at TEXT NOT NULL,
  decided_at TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  FOREIGN KEY(assessment_id) REFERENCES assessments(assessment_id)
);

CREATE TABLE IF NOT EXISTS tutor_messages (
  message_id TEXT PRIMARY KEY,
  presentation_id TEXT,
  session_id TEXT NOT NULL,
  question_id TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
  content TEXT NOT NULL,
  created_at TEXT NOT NULL,
  provenance_json TEXT NOT NULL,
  FOREIGN KEY(presentation_id) REFERENCES review_presentations(presentation_id),
  FOREIGN KEY(session_id) REFERENCES review_sessions(session_id)
);

-- Tutor's tentative, non-authoritative live grade for a presentation, one row per changed rating.
CREATE TABLE IF NOT EXISTS tutor_grades (
  grade_id TEXT PRIMARY KEY,
  presentation_id TEXT NOT NULL,
  session_id TEXT NOT NULL,
  concept_id TEXT NOT NULL,
  question_id TEXT NOT NULL,
  tutor_job_id TEXT,
  rating INTEGER NOT NULL CHECK (rating IN (1,2,3,4)),
  label TEXT NOT NULL,
  rationale_markdown TEXT NOT NULL,
  created_at TEXT NOT NULL,
  provenance_json TEXT NOT NULL,
  FOREIGN KEY(presentation_id) REFERENCES review_presentations(presentation_id),
  FOREIGN KEY(session_id) REFERENCES review_sessions(session_id)
);

CREATE INDEX IF NOT EXISTS tutor_grades_presentation_idx ON tutor_grades(presentation_id, created_at);

CREATE TABLE IF NOT EXISTS tutor_jobs (
  job_id TEXT PRIMARY KEY,
  presentation_id TEXT NOT NULL,
  session_id TEXT NOT NULL,
  question_id TEXT NOT NULL,
  user_message_id TEXT NOT NULL,
  assistant_message_id TEXT NOT NULL,
  idempotency_key TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed')),
  error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  completed_at TEXT,
  FOREIGN KEY(presentation_id) REFERENCES review_presentations(presentation_id),
  FOREIGN KEY(session_id) REFERENCES review_sessions(session_id),
  FOREIGN KEY(user_message_id) REFERENCES tutor_messages(message_id),
  FOREIGN KEY(assistant_message_id) REFERENCES tutor_messages(message_id)
);

-- A standalone, non-review-session chat with the tutor used to draft a new concept from scratch or
-- edit an existing one (optionally from a discussed image) before the user saves or discards it.
-- Persisted so it survives a reload. Global singleton: at most one row may be
-- 'active' at a time, enforced below by a partial unique index, not just application code.
-- concept_id: which concept this chat's *conclusion* produced/updated -- NULL while active, NULL
--   if discarded, set only on a successful save (audit trail; never read to drive UI behavior).
-- editing_concept_id: which concept this chat is *for*, known immediately for an edit chat (set at
--   creation) and always NULL for a from-scratch draft -- the operational field the app checks on
--   every boot to decide whether to force the locked edit screen. A different fact from
--   concept_id, which isn't known until conclusion.
CREATE TABLE IF NOT EXISTS concept_chats (
  chat_id TEXT PRIMARY KEY,
  deck_id TEXT,
  status TEXT NOT NULL CHECK (status IN ('active', 'archived')),
  concept_id TEXT,
  editing_concept_id TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  FOREIGN KEY(deck_id) REFERENCES decks(deck_id),
  FOREIGN KEY(concept_id) REFERENCES concepts(concept_id),
  FOREIGN KEY(editing_concept_id) REFERENCES concepts(concept_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS one_active_concept_chat ON concept_chats(status) WHERE status = 'active';

CREATE TABLE IF NOT EXISTS concept_chat_messages (
  message_id TEXT PRIMARY KEY,
  chat_id TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
  content TEXT NOT NULL,
  attachment_path TEXT,
  attachment_media_type TEXT,
  created_at TEXT NOT NULL,
  provenance_json TEXT NOT NULL,
  FOREIGN KEY(chat_id) REFERENCES concept_chats(chat_id)
);

CREATE INDEX IF NOT EXISTS concept_chat_messages_chat_idx ON concept_chat_messages(chat_id, created_at);

-- A tutor_messages or concept_chat_messages row's attachments, zero or more, in send order.
-- message_id is globally unique (new_id(), unscoped by table) so one table serves both parents.
-- The legacy singular attachment_path/attachment_media_type columns on those two tables are no
-- longer written (superseded by this table) but left in place -- harmless, avoids a DROP COLUMN
-- migration on an already-deployed database.
CREATE TABLE IF NOT EXISTS message_attachments (
  message_id TEXT NOT NULL,
  position INTEGER NOT NULL,
  path TEXT NOT NULL,
  media_type TEXT NOT NULL,
  filename TEXT,
  PRIMARY KEY (message_id, position)
);

CREATE INDEX IF NOT EXISTS message_attachments_message_idx ON message_attachments(message_id);

CREATE TABLE IF NOT EXISTS concept_chat_jobs (
  job_id TEXT PRIMARY KEY,
  chat_id TEXT NOT NULL,
  user_message_id TEXT NOT NULL,
  assistant_message_id TEXT NOT NULL,
  idempotency_key TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed')),
  error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  completed_at TEXT,
  FOREIGN KEY(chat_id) REFERENCES concept_chats(chat_id),
  FOREIGN KEY(user_message_id) REFERENCES concept_chat_messages(message_id),
  FOREIGN KEY(assistant_message_id) REFERENCES concept_chat_messages(message_id)
);

CREATE TABLE IF NOT EXISTS idempotency_keys (
  key TEXT PRIMARY KEY,
  operation TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('running', 'succeeded', 'failed')),
  response_json TEXT NOT NULL,
  error_json TEXT,
  updated_at TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS generation_batches (
  batch_id TEXT PRIMARY KEY,
  purpose TEXT NOT NULL CHECK (purpose IN ('initial', 'replacement')),
  deck_id TEXT,
  session_id TEXT UNIQUE,
  status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'completed')),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  FOREIGN KEY(deck_id) REFERENCES decks(deck_id),
  FOREIGN KEY(session_id) REFERENCES review_sessions(session_id)
);

CREATE TABLE IF NOT EXISTS generation_batch_concepts (
  batch_id TEXT NOT NULL,
  concept_id TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('pending', 'completed')),
  question_id TEXT,
  PRIMARY KEY(batch_id, concept_id),
  FOREIGN KEY(batch_id) REFERENCES generation_batches(batch_id),
  FOREIGN KEY(concept_id) REFERENCES concepts(concept_id)
);

-- Mirrors generation_batches/generation_batch_concepts: one evaluation batch per closed session.
CREATE TABLE IF NOT EXISTS evaluation_batches (
  batch_id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'completed')),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  FOREIGN KEY(session_id) REFERENCES review_sessions(session_id)
);

CREATE TABLE IF NOT EXISTS evaluation_batch_concepts (
  batch_id TEXT NOT NULL,
  concept_id TEXT NOT NULL,
  question_id TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('pending', 'completed')),
  attempt_id TEXT,
  assessment_id TEXT,
  decision_id TEXT,
  PRIMARY KEY(batch_id, concept_id),
  FOREIGN KEY(batch_id) REFERENCES evaluation_batches(batch_id),
  FOREIGN KEY(concept_id) REFERENCES concepts(concept_id)
);

-- Every org file with a roam `:ID:` property, whether or not it was ever converted to a concept --
-- the index the tutor uses for graph browsing and connected-node context, independent of which
-- nodes are curated into review-worthy concepts.
CREATE TABLE IF NOT EXISTS roam_nodes (
  node_id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  file_path TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  markdown TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS roam_links (
  from_node_id TEXT NOT NULL,
  to_node_id TEXT NOT NULL,
  PRIMARY KEY(from_node_id, to_node_id),
  FOREIGN KEY(from_node_id) REFERENCES roam_nodes(node_id)
);

CREATE INDEX IF NOT EXISTS roam_links_to_idx ON roam_links(to_node_id);

-- Which roam nodes a concept was derived from / referenced at generation time -- bounds the search
-- for "which concepts might be affected" when a roam node changes to just these rows.
--
-- Deliberately no FOREIGN KEY on roam_node_id -> roam_nodes: a concept's "From Files"/"Choose
-- Folder" conversion and the full-folder roam index sync are two independent calls with no
-- guaranteed ordering, so a dependency on a not-yet-indexed node id must be allowed to exist
-- briefly -- it becomes a valid reference the moment that node is synced, same id either way.
CREATE TABLE IF NOT EXISTS concept_roam_dependencies (
  concept_id TEXT NOT NULL,
  roam_node_id TEXT NOT NULL,
  PRIMARY KEY(concept_id, roam_node_id),
  FOREIGN KEY(concept_id) REFERENCES concepts(concept_id)
);

CREATE INDEX IF NOT EXISTS concept_roam_dependencies_node_idx ON concept_roam_dependencies(roam_node_id);

CREATE TABLE IF NOT EXISTS question_roam_dependencies (
  question_id TEXT NOT NULL,
  roam_node_id TEXT NOT NULL,
  PRIMARY KEY(question_id, roam_node_id),
  FOREIGN KEY(question_id) REFERENCES prepared_questions(question_id)
);

CREATE INDEX IF NOT EXISTS question_roam_dependencies_node_idx ON question_roam_dependencies(roam_node_id);

CREATE TABLE IF NOT EXISTS projection_checkpoints (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  source_revision TEXT NOT NULL,
  projected_at TEXT NOT NULL
);
