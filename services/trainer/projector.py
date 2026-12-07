import json
from pathlib import Path
from typing import Dict, Iterable

from .learning_repo import GitWriter
from .session_queue import unresolved_retries_from_state
from .storage import Store, dumps
from .timeutils import utc_now_iso


class ProjectionError(RuntimeError):
    pass


class Projector:
    def __init__(self, store: Store, repo: GitWriter):
        self.store = store
        self.repo = repo

    def rebuild(self) -> Dict:
        events = list(self._events())
        self.store.recreate_learning_projection()
        with self.store.connect() as conn:
            for event in events:
                self._apply(conn, event)
            conn.execute(
                """
                INSERT OR REPLACE INTO projection_checkpoints (id, source_revision, projected_at)
                VALUES (1, ?, ?)
                """,
                (self.repo.current_revision(), utc_now_iso()),
            )
        result = {"projected_events": len(events), "source_revision": self.repo.current_revision()}
        # Roam graph structure is deliberately not event-sourced (it's re-derived from the synced
        # org-roam folder, not duplicated in our own history) -- so a fresh rebuild always starts
        # with an empty roam_nodes/roam_links, even though concept/question events referencing roam
        # nodes already replayed correctly above. Fail loudly rather than silently leaving the app
        # usable with a half-recovered graph: the operator must re-run the roam folder sync (e.g.
        # `roam_sync_watch.py --folder <synced roam folder> --server-url <this server>`, which does
        # one sync pass immediately before it starts polling) before the recovery is complete.
        unresolved = self._unresolved_roam_dependency_count()
        if unresolved:
            raise ProjectionError(
                f"Projection rebuilt, but {unresolved} concept(s)/question(s) reference org-roam "
                "nodes that are not indexed in this database. Run the roam folder sync against this "
                "server before the app is safe to use (concepts/questions/review history are correct "
                "already; only the roam graph itself is still missing)."
            )
        return result

    def _unresolved_roam_dependency_count(self) -> int:
        with self.store.connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS n FROM (
                    SELECT roam_node_id FROM concept_roam_dependencies
                    UNION
                    SELECT roam_node_id FROM question_roam_dependencies
                ) deps
                WHERE deps.roam_node_id NOT IN (SELECT node_id FROM roam_nodes)
                """
            ).fetchone()
        return row["n"]

    def _events(self) -> Iterable[Dict]:
        events_root = self.repo.repo_path / "events"
        if not events_root.exists():
            return []
        files = sorted(events_root.glob("**/*.json"))
        events = []
        for path in files:
            events.append(json.loads(path.read_text(encoding="utf-8")))
        return sorted(events, key=lambda item: (item["created_at"], item["event_id"]))

    def _apply(self, conn, event: Dict) -> None:
        event_type = event["event_type"]
        payload = event["payload"]
        if event_type == "deck_created":
            deck = payload["deck"]
            conn.execute(
                """
                INSERT OR REPLACE INTO decks
                (deck_id, title, created_at, updated_at, source_revision)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    deck["deck_id"],
                    deck["title"],
                    deck["created_at"],
                    deck["updated_at"],
                    deck.get("source_revision"),
                ),
            )
        elif event_type == "deck_deleted":
            conn.execute("DELETE FROM decks WHERE deck_id = ?", (payload["deck"]["deck_id"],))
        elif event_type in {"concept_created", "concept_updated"}:
            concept = payload["concept"]
            conn.execute(
                """
                INSERT OR REPLACE INTO concepts
                (concept_id, deck_id, title, markdown, created_at, updated_at, source_revision, archived, roam_node_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    concept["concept_id"],
                    concept["deck_id"],
                    concept["title"],
                    concept["markdown"],
                    concept["created_at"],
                    concept["updated_at"],
                    concept.get("source_revision"),
                    concept.get("archived", 0),
                    concept.get("roam_node_id"),
                ),
            )
            if concept.get("roam_node_id"):
                conn.execute(
                    "INSERT OR IGNORE INTO concept_roam_dependencies (concept_id, roam_node_id) VALUES (?, ?)",
                    (concept["concept_id"], concept["roam_node_id"]),
                )
        elif event_type == "concept_deck_assigned":
            conn.execute(
                "UPDATE concepts SET deck_id = ?, updated_at = ? WHERE concept_id = ?",
                (payload["deck_id"], payload["assigned_at"], payload["concept_id"]),
            )
        elif event_type == "concept_promoted_to_roam_node":
            # Only the concept's own roam_node_id/concept_roam_dependencies pointer is event-sourced
            # here -- the roam_nodes row itself is deliberately not (same as the rest of the roam
            # graph, see Projector.rebuild()'s comment), so it reappears only once the operator
            # re-syncs the roam folder after a rebuild.
            conn.execute(
                "UPDATE concepts SET roam_node_id = ?, updated_at = ? WHERE concept_id = ?",
                (payload["roam_node_id"], payload["promoted_at"], payload["concept_id"]),
            )
            conn.execute(
                "INSERT OR IGNORE INTO concept_roam_dependencies (concept_id, roam_node_id) VALUES (?, ?)",
                (payload["concept_id"], payload["roam_node_id"]),
            )
            # roam_dropbox_sync_pending is left at its column default (0) here on purpose -- if the
            # promotion's own sync attempt failed, the roam_dropbox_sync_queued event written
            # immediately after this one (same promote call) is what sets it to 1 on replay.
        elif event_type == "roam_dropbox_sync_queued":
            conn.execute(
                "UPDATE concepts SET roam_dropbox_sync_pending = 1 WHERE concept_id = ?",
                (payload["concept_id"],),
            )
        elif event_type == "roam_dropbox_sync_resolved":
            conn.execute(
                "UPDATE concepts SET roam_dropbox_sync_pending = 0 WHERE concept_id = ?",
                (payload["concept_id"],),
            )
        elif event_type == "question_activated":
            question = payload["question"]
            conn.execute(
                "UPDATE prepared_questions SET state = 'retired', retired_at = ? WHERE concept_id = ? AND state = 'active'",
                (event["created_at"], question["primary_concept_id"]),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO prepared_questions
                (question_id, concept_id, user_question_markdown, hidden_reference_answer,
                 hidden_rubric, tested_aspect, variation_type, source_revision, state,
                 retry_enqueued_at, created_at, retired_at, provenance_json, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                _question_row(question),
            )
            for roam_node_id in question.get("connected_roam_node_ids", []):
                conn.execute(
                    "INSERT OR IGNORE INTO question_roam_dependencies (question_id, roam_node_id) VALUES (?, ?)",
                    (question["question_id"], roam_node_id),
                )
        elif event_type == "review_session_started":
            session = payload["session"]
            conn.execute(
                """
                INSERT OR REPLACE INTO review_sessions
                (session_id, deck_id, status, created_at, updated_at, focused_presentation_id, queue_state_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session["session_id"],
                    session["deck_id"],
                    session["status"],
                    session["created_at"],
                    session["updated_at"],
                    session.get("focused_presentation_id"),
                    dumps(session["queue_state"]),
                ),
            )
        elif event_type == "question_presented":
            presentation = payload["presentation"]
            _insert_presentation(conn, presentation)
            if "queue_state" in payload:
                conn.execute(
                    """
                    UPDATE review_sessions
                    SET focused_presentation_id = ?, updated_at = ?, queue_state_json = ?
                    WHERE session_id = ?
                    """,
                    (
                        presentation["presentation_id"],
                        presentation["shown_at"],
                        dumps(payload["queue_state"]),
                        presentation["session_id"],
                    ),
                )
            else:
                conn.execute(
                    "UPDATE review_sessions SET focused_presentation_id = ?, updated_at = ? WHERE session_id = ?",
                    (presentation["presentation_id"], presentation["shown_at"], presentation["session_id"]),
                )
        elif event_type == "answer_revealed":
            conn.execute(
                """
                UPDATE review_presentations
                SET status = CASE WHEN status = 'presented' THEN 'answer_revealed' ELSE status END,
                    answer_revealed_at = COALESCE(answer_revealed_at, ?)
                WHERE presentation_id = ?
                """,
                (payload["revealed_at"], payload["presentation_id"]),
            )
        elif event_type == "presentation_focused":
            conn.execute(
                "UPDATE review_sessions SET focused_presentation_id = ?, updated_at = ? WHERE session_id = ?",
                (payload["presentation_id"], payload["focused_at"], payload["session_id"]),
            )
        elif event_type in {"review_session_completed", "review_session_stopped"}:
            session = payload["session"]
            conn.execute(
                """
                UPDATE review_sessions
                SET status = ?, updated_at = ?, focused_presentation_id = ?, queue_state_json = ?
                WHERE session_id = ?
                """,
                (
                    session["status"],
                    session["updated_at"],
                    session.get("focused_presentation_id"),
                    dumps(session["queue_state"]),
                    session["session_id"],
                ),
            )
            # Historically only "stopped" sessions durably marked unresolved retries (Complete
            # required an empty queue, so there was nothing to mark). finish_session now always
            # marks whatever's still actually unresolved -- even on a "completed" session -- so this
            # runs for both event types; it's a no-op when the queue's retries are empty.
            _mark_unresolved_retries(conn, session["queue_state"], session["updated_at"])
        elif event_type == "review_attempt_submitted":
            attempt = payload["attempt"]
            conn.execute(
                """
                INSERT OR REPLACE INTO review_attempts
                (attempt_id, presentation_id, session_id, concept_id, question_id, idempotency_key,
                 attempt_number, answer_markdown, submitted_at, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attempt["attempt_id"],
                    attempt.get("presentation_id"),
                    attempt["session_id"],
                    attempt["concept_id"],
                    attempt["question_id"],
                    attempt.get("idempotency_key") or event.get("idempotency_key"),
                    attempt["attempt_number"],
                    attempt["answer_markdown"],
                    attempt["submitted_at"],
                    attempt["status"],
                ),
            )
            for presentation_id in payload.get("presentation_ids") or []:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO review_attempt_presentations (attempt_id, presentation_id)
                    VALUES (?, ?)
                    """,
                    (attempt["attempt_id"], presentation_id),
                )
        elif event_type == "manual_rating_submitted":
            attempt = payload["attempt"]
            assessment = payload["assessment"]
            decision = payload["decision"]
            conn.execute(
                """
                INSERT OR REPLACE INTO review_attempts
                (attempt_id, presentation_id, session_id, concept_id, question_id, idempotency_key,
                 attempt_number, answer_markdown, submitted_at, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                _attempt_row(attempt, event),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO assessments
                (assessment_id, attempt_id, concept_id, question_id, assessed_at, user_feedback_markdown,
                 diagnosis_json, confidence, scheduling_signal_json, provenance_json, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                _assessment_row(assessment),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO schedule_decisions
                (decision_id, assessment_id, concept_id, scheduler, scheduler_config_revision,
                 previous_state_json, next_state_json, next_due_at, decided_at, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                _decision_row(decision),
            )
            conn.execute(
                """
                UPDATE review_presentations
                SET status = 'manual_rated', closed_at = ?
                WHERE presentation_id = ?
                """,
                (payload["presentation"]["closed_at"], payload["presentation"]["presentation_id"]),
            )
            if payload.get("next_presentation"):
                _insert_presentation(conn, payload["next_presentation"])
            conn.execute(
                """
                UPDATE review_sessions
                SET queue_state_json = ?, focused_presentation_id = COALESCE(?, focused_presentation_id), updated_at = ?
                WHERE session_id = ?
                """,
                (
                    dumps(payload["queue_state"]),
                    payload["next_presentation"]["presentation_id"] if payload.get("next_presentation") else None,
                    payload["presentation"]["closed_at"],
                    attempt["session_id"],
                ),
            )
        elif event_type == "presentation_finished_from_chat":
            # The event carries the attempt as submitted ('pending'); the event itself means the
            # evaluation came back, so replay it as 'assessed' -- left 'pending', a rebuilt chat
            # would look ungraded and the background grader would grade it again.
            attempt = {**payload["attempt"], "status": "assessed"}
            conn.execute(
                """
                INSERT OR REPLACE INTO review_attempts
                (attempt_id, presentation_id, session_id, concept_id, question_id, idempotency_key,
                 attempt_number, answer_markdown, submitted_at, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                _attempt_row(attempt, event),
            )
            for presentation_id in payload["presentation_ids"]:
                conn.execute(
                    "INSERT OR IGNORE INTO review_attempt_presentations (attempt_id, presentation_id) VALUES (?, ?)",
                    (attempt["attempt_id"], presentation_id),
                )
            if payload["verdict"] == "graded":
                conn.execute(
                    """
                    INSERT OR REPLACE INTO assessments
                    (assessment_id, attempt_id, concept_id, question_id, assessed_at, user_feedback_markdown,
                     diagnosis_json, confidence, scheduling_signal_json, provenance_json, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    _assessment_row(payload["assessment"]),
                )
                conn.execute(
                    """
                    INSERT OR REPLACE INTO schedule_decisions
                    (decision_id, assessment_id, concept_id, scheduler, scheduler_config_revision,
                     previous_state_json, next_state_json, next_due_at, decided_at, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    _decision_row(payload["decision"]),
                )
                if payload.get("retry_enqueued_at"):
                    conn.execute(
                        "UPDATE prepared_questions SET retry_enqueued_at = COALESCE(retry_enqueued_at, ?) WHERE question_id = ?",
                        (payload["retry_enqueued_at"], attempt["question_id"]),
                    )
                else:
                    conn.execute(
                        "UPDATE prepared_questions SET retry_enqueued_at = NULL WHERE question_id = ?",
                        (attempt["question_id"],),
                    )
                if payload.get("generation_batch"):
                    batch = payload["generation_batch"]
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO generation_batches
                        (batch_id, purpose, deck_id, session_id, status, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            batch["batch_id"],
                            batch["purpose"],
                            batch.get("deck_id"),
                            batch.get("session_id"),
                            batch["status"],
                            batch["created_at"],
                            batch["updated_at"],
                        ),
                    )
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO generation_batch_concepts (batch_id, concept_id, status, question_id)
                        VALUES (?, ?, 'pending', NULL)
                        """,
                        (batch["batch_id"], payload["concept_id"]),
                    )
            if payload["presentation_ids"]:
                placeholders = ",".join("?" for _ in payload["presentation_ids"])
                conn.execute(
                    f"""
                    UPDATE review_presentations SET status = 'assessed', closed_at = ?
                    WHERE presentation_id IN ({placeholders})
                    """,
                    (payload["closed_at"], *payload["presentation_ids"]),
                )
            if payload.get("next_presentation"):
                _insert_presentation(conn, payload["next_presentation"])
            conn.execute(
                """
                UPDATE review_sessions
                SET queue_state_json = ?, focused_presentation_id = COALESCE(?, focused_presentation_id), updated_at = ?
                WHERE session_id = ?
                """,
                (
                    dumps(payload["queue_state"]),
                    payload["next_presentation"]["presentation_id"] if payload.get("next_presentation") else None,
                    payload["closed_at"],
                    attempt["session_id"],
                ),
            )
        elif event_type == "review_attempt_assessment_failed":
            attempt = payload["attempt"]
            conn.execute(
                "UPDATE review_attempts SET status = 'assessment_failed' WHERE attempt_id = ?",
                (attempt["attempt_id"],),
            )
        elif event_type == "assessment_recorded":
            assessment = payload["assessment"]
            conn.execute(
                """
                INSERT OR REPLACE INTO assessments
                (assessment_id, attempt_id, concept_id, question_id, assessed_at, user_feedback_markdown,
                 diagnosis_json, confidence, scheduling_signal_json, provenance_json, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                _assessment_row(assessment),
            )
            if assessment["scheduling_signal"]["label"] != "Again":
                conn.execute(
                    "UPDATE prepared_questions SET retry_enqueued_at = NULL WHERE question_id = ?",
                    (assessment["question_id"],),
                )
            conn.execute(
                "UPDATE review_attempts SET status = 'assessed' WHERE attempt_id = ?",
                (assessment["attempt_id"],),
            )
            conn.execute(
                """
                UPDATE review_presentations
                SET status = 'assessed', closed_at = ?
                WHERE presentation_id = (
                  SELECT presentation_id FROM review_attempts WHERE attempt_id = ?
                )
                """,
                (assessment["assessed_at"], assessment["attempt_id"]),
            )
        elif event_type == "schedule_decided":
            decision = payload["decision"]
            conn.execute(
                """
                INSERT OR REPLACE INTO schedule_decisions
                (decision_id, assessment_id, concept_id, scheduler, scheduler_config_revision,
                 previous_state_json, next_state_json, next_due_at, decided_at, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                _decision_row(decision),
            )
        elif event_type == "tutor_message_recorded":
            for message in payload["messages"]:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO tutor_messages
                    (message_id, presentation_id, session_id, question_id, role, content, created_at, provenance_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    _tutor_message_row(message),
                )
                _replay_message_attachments(conn, message)
        elif event_type == "tutor_grade_recorded":
            grade = payload["grade"]
            conn.execute(
                """
                INSERT OR REPLACE INTO tutor_grades
                (grade_id, presentation_id, session_id, concept_id, question_id, tutor_job_id,
                 rating, label, rationale_markdown, created_at, provenance_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                _tutor_grade_row(grade),
            )
        elif event_type == "concept_chat_created":
            chat = payload["chat"]
            conn.execute(
                """
                INSERT OR REPLACE INTO concept_chats
                (chat_id, deck_id, status, concept_id, editing_concept_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chat["chat_id"],
                    chat["deck_id"],
                    chat["status"],
                    chat.get("concept_id"),
                    chat.get("editing_concept_id"),
                    chat["created_at"],
                    chat["updated_at"],
                ),
            )
        elif event_type == "concept_chat_concluded":
            conn.execute(
                "UPDATE concept_chats SET status = 'archived', concept_id = ?, updated_at = ? WHERE chat_id = ?",
                (payload.get("concept_id"), payload["concluded_at"], payload["chat_id"]),
            )
        elif event_type == "concept_chat_message_recorded":
            for message in payload["messages"]:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO concept_chat_messages
                    (message_id, chat_id, role, content, attachment_path, attachment_media_type, created_at, provenance_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    _concept_chat_message_row(message),
                )
                _replay_message_attachments(conn, message)
        elif event_type == "evaluation_batch_created":
            batch = payload["batch"]
            conn.execute(
                """
                INSERT OR REPLACE INTO evaluation_batches
                (batch_id, session_id, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (batch["batch_id"], batch["session_id"], batch["status"], batch["created_at"], batch["updated_at"]),
            )
            for item in payload.get("concepts", []):
                conn.execute(
                    """
                    INSERT OR REPLACE INTO evaluation_batch_concepts
                    (batch_id, concept_id, question_id, status, attempt_id, assessment_id, decision_id)
                    VALUES (?, ?, ?, 'pending', NULL, NULL, NULL)
                    """,
                    (batch["batch_id"], item["concept_id"], item["question_id"]),
                )
        elif event_type == "evaluation_batch_completed":
            batch = payload["batch"]
            conn.execute(
                "UPDATE evaluation_batches SET status = ?, updated_at = ? WHERE batch_id = ?",
                (batch["status"], batch["updated_at"], batch["batch_id"]),
            )
            for outcome in payload.get("outcomes", []):
                conn.execute(
                    """
                    UPDATE evaluation_batch_concepts
                    SET status = 'completed', attempt_id = ?, assessment_id = ?, decision_id = ?
                    WHERE batch_id = ? AND concept_id = ?
                    """,
                    (
                        outcome.get("attempt_id"),
                        outcome.get("assessment_id"),
                        outcome.get("decision_id"),
                        batch["batch_id"],
                        outcome["concept_id"],
                    ),
                )
                presentation_ids = outcome.get("presentation_ids") or []
                if presentation_ids:
                    placeholders = ",".join("?" for _ in presentation_ids)
                    conn.execute(
                        f"""
                        UPDATE review_presentations
                        SET status = 'assessed', closed_at = COALESCE(closed_at, ?)
                        WHERE presentation_id IN ({placeholders})
                        """,
                        (batch["updated_at"], *presentation_ids),
                    )
                if outcome.get("retry_enqueued_at"):
                    conn.execute(
                        """
                        UPDATE prepared_questions
                        SET retry_enqueued_at = COALESCE(retry_enqueued_at, ?)
                        WHERE question_id = ?
                        """,
                        (outcome["retry_enqueued_at"], outcome["question_id"]),
                    )
                else:
                    generation_batch = conn.execute(
                        "SELECT batch_id FROM generation_batches WHERE session_id = ?",
                        (batch["session_id"],),
                    ).fetchone()
                    if generation_batch:
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO generation_batch_concepts
                            (batch_id, concept_id, status, question_id)
                            VALUES (?, ?, 'pending', NULL)
                            """,
                            (generation_batch["batch_id"], outcome["concept_id"]),
                        )
        elif event_type == "generation_batch_created":
            batch = payload["batch"]
            if "purpose" not in batch:
                raise ProjectionError(
                    f"generation_batch_created event {event['event_id']} is missing required batch.purpose"
                )
            conn.execute(
                """
                INSERT OR REPLACE INTO generation_batches
                (batch_id, purpose, deck_id, session_id, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    batch["batch_id"],
                    batch["purpose"],
                    batch.get("deck_id"),
                    batch.get("session_id"),
                    batch["status"],
                    batch["created_at"],
                    batch["updated_at"],
                ),
            )
            for concept_id in payload["concept_ids"]:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO generation_batch_concepts
                    (batch_id, concept_id, status, question_id)
                    VALUES (?, ?, 'pending', NULL)
                    """,
                    (batch["batch_id"], concept_id),
                )
        elif event_type == "generation_batch_completed":
            batch = payload["batch"]
            conn.execute(
                "UPDATE generation_batches SET status = ?, updated_at = ? WHERE batch_id = ?",
                (batch["status"], batch["updated_at"], batch["batch_id"]),
            )
            for concept in payload.get("concepts", []):
                conn.execute(
                    """
                    UPDATE generation_batch_concepts
                    SET status = ?, question_id = ?
                    WHERE batch_id = ? AND concept_id = ?
                    """,
                    (
                        concept["status"],
                        concept.get("question_id"),
                        concept["batch_id"],
                        concept["concept_id"],
                    ),
                )
        elif event_type == "idempotency_recorded":
            # Restores the idempotency-key replay guarantee across a rebuild -- idempotency_keys otherwise
            # has no projector branch at all, so a delayed retry of an already-succeeded pre-rebuild
            # mutation would silently re-execute instead of returning this cached response.
            conn.execute(
                """
                INSERT OR REPLACE INTO idempotency_keys
                (key, operation, status, response_json, error_json, created_at, updated_at)
                VALUES (?, ?, 'succeeded', ?, NULL, ?, ?)
                """,
                (payload["key"], payload["operation"], dumps(payload["response"]), event["created_at"], event["created_at"]),
            )

def _question_row(question: Dict):
    return (
        question["question_id"],
        question["primary_concept_id"],
        question["user_question_markdown"],
        question["hidden_reference_answer"],
        question["hidden_rubric"],
        question["tested_aspect"],
        question["variation_type"],
        question.get("source_revision"),
        "active",
        None,
        question["created_at"],
        None,
        dumps(question["provenance"]),
        dumps(question),
    )


def _insert_presentation(conn, presentation: Dict) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO review_presentations
        (presentation_id, session_id, concept_id, question_id, source, status,
         shown_at, answer_revealed_at, closed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            presentation["presentation_id"],
            presentation["session_id"],
            presentation["concept_id"],
            presentation["question_id"],
            presentation["source"],
            presentation["status"],
            presentation["shown_at"],
            presentation.get("answer_revealed_at"),
            presentation.get("closed_at"),
        ),
    )


def _attempt_row(attempt: Dict, event: Dict):
    return (
        attempt["attempt_id"],
        attempt.get("presentation_id"),
        attempt["session_id"],
        attempt["concept_id"],
        attempt["question_id"],
        attempt.get("idempotency_key") or event.get("idempotency_key"),
        attempt["attempt_number"],
        attempt["answer_markdown"],
        attempt["submitted_at"],
        attempt["status"],
    )


def _replay_message_attachments(conn, message: Dict) -> None:
    """Rebuilds a message's message_attachments rows from its event payload.

    Handles both shapes found in the git event log: new events carry message["attachments"] (a
    list), while an event written before this field existed carries the legacy singular
    message["attachment_path"]/["attachment_media_type"] -- wrapped into a one-item list here so a
    --rebuild-projection on an already-deployed log keeps restoring old attachments correctly
    without a data migration.
    """
    attachments = message.get("attachments")
    if attachments is None:
        path = message.get("attachment_path")
        attachments = [{"path": path, "media_type": message.get("attachment_media_type")}] if path else []
    for position, attachment in enumerate(attachments):
        conn.execute(
            "INSERT OR REPLACE INTO message_attachments (message_id, position, path, media_type, filename) VALUES (?, ?, ?, ?, ?)",
            (message["message_id"], position, attachment["path"], attachment["media_type"], attachment.get("filename")),
        )


def _tutor_message_row(message: Dict):
    return (
        message["message_id"],
        message.get("presentation_id"),
        message["session_id"],
        message["question_id"],
        message["role"],
        message["content"],
        message["created_at"],
        dumps(message["provenance"]),
    )


def _tutor_grade_row(grade: Dict):
    return (
        grade["grade_id"],
        grade["presentation_id"],
        grade["session_id"],
        grade["concept_id"],
        grade["question_id"],
        grade.get("tutor_job_id"),
        grade["rating"],
        grade["label"],
        grade["rationale_markdown"],
        grade["created_at"],
        dumps(grade["provenance"]),
    )


def _concept_chat_message_row(message: Dict):
    return (
        message["message_id"],
        message["chat_id"],
        message["role"],
        message["content"],
        message.get("attachment_path"),
        message.get("attachment_media_type"),
        message["created_at"],
        dumps(message["provenance"]),
    )


def _mark_unresolved_retries(conn, state: Dict, now: str) -> None:
    for retry in unresolved_retries_from_state(state):
        conn.execute(
            """
            UPDATE prepared_questions
            SET retry_enqueued_at = COALESCE(retry_enqueued_at, ?)
            WHERE question_id = ? AND state = 'active'
            """,
            (retry.get("enqueued_at") or now, retry["question_id"]),
        )


def _assessment_row(assessment: Dict):
    return (
        assessment["assessment_id"],
        assessment["attempt_id"],
        assessment["concept_id"],
        assessment["question_id"],
        assessment["assessed_at"],
        assessment["user_feedback_markdown"],
        dumps(assessment["diagnosis"]),
        assessment["confidence"],
        dumps(assessment["scheduling_signal"]),
        dumps(assessment["provenance"]),
        dumps(assessment),
    )


def _decision_row(decision: Dict):
    return (
        decision["decision_id"],
        decision["assessment_id"],
        decision["concept_id"],
        decision["scheduler"],
        decision["scheduler_config_revision"],
        dumps(decision["previous_state"]),
        dumps(decision["next_state"]),
        decision["next_due_at"],
        decision["decided_at"],
        dumps(decision),
    )
