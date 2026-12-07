from typing import Dict, List

from ..storage import dumps, loads
from . import clock
from .common import AppError, INITIAL_GENERATION_BATCH_ID, REPLACEMENT_GENERATION_BATCH_ID


class QuestionPipelineMixin:
    """Question generation: generation batches the worker drains, and the prepared questions they
    produce ahead of review time."""

    # Loads one generation batch with its concept work items.
    def get_generation_batch(self, batch_id: str) -> Dict:
        batch = self.store.one("SELECT * FROM generation_batches WHERE batch_id = ?", (batch_id,))
        if not batch:
            raise AppError("Generation batch not found")
        concepts = self.store.all("SELECT * FROM generation_batch_concepts WHERE batch_id = ? ORDER BY concept_id", (batch_id,))
        return {"batch": batch, "concepts": concepts}

    # Processes all pending or running generation batches.
    def process_generation_batches(self) -> Dict:
        self.runtime_log.info("generation.process.started")
        batches = self.store.all(
            """
            SELECT DISTINCT b.*
            FROM generation_batches b
            LEFT JOIN generation_batch_concepts c ON c.batch_id = b.batch_id
            WHERE b.status IN ('pending', 'running') OR c.status = 'pending'
            ORDER BY b.created_at
            """
        )
        self.runtime_log.info("generation.process.loaded", batch_count=len(batches))
        processed = []
        try:
            for batch in batches:
                self._process_batch(batch)
                processed.append(batch["batch_id"])
        except Exception as exc:
            self.runtime_log.error("generation.process.failed", exc, processed_batches=processed)
            raise
        self.runtime_log.info("generation.process.succeeded", processed_batches=processed)
        return {"processed_batches": processed}

    # Generates initial or replacement questions for each pending concept in a batch.
    def _process_batch(self, batch: Dict) -> None:
        now = clock.now()
        with self.store.connect() as conn:
            conn.execute(
                "UPDATE generation_batches SET status = 'running', updated_at = ? WHERE batch_id = ?",
                (now, batch["batch_id"]),
            )
        concepts = self.store.all(
            "SELECT * FROM generation_batch_concepts WHERE batch_id = ? AND status = 'pending' ORDER BY concept_id",
            (batch["batch_id"],),
        )
        self.runtime_log.info(
            "generation.batch.started",
            batch_id=batch["batch_id"],
            purpose=batch["purpose"],
            pending_concept_count=len(concepts),
        )
        for item in concepts:
            concept = self._concept(item["concept_id"])
            self.runtime_log.info(
                "generation.concept.started",
                batch_id=batch["batch_id"],
                purpose=batch["purpose"],
                concept_id=concept["concept_id"],
            )
            # Re-check because another worker may have completed this item after the pending-list read.
            existing = self.store.one(
                "SELECT * FROM generation_batch_concepts WHERE batch_id = ? AND concept_id = ? AND status = 'completed'",
                (batch["batch_id"], item["concept_id"]),
            )
            if existing:
                self.runtime_log.info(
                    "generation.concept.skipped_completed",
                    batch_id=batch["batch_id"],
                    purpose=batch["purpose"],
                    concept_id=concept["concept_id"],
                    question_id=existing.get("question_id"),
                )
                continue
            history = self.store.all(
                "SELECT * FROM prepared_questions WHERE concept_id = ? ORDER BY created_at",
                (concept["concept_id"],),
            )
            try:
                if batch["purpose"] == "initial":
                    active = self._active_question(concept["concept_id"])
                    question_exists = active is not None
                    question = active or self._generate_question_for_concept(
                        concept,
                        history=[],
                        idempotency_key=f"{batch['batch_id']}:{concept['concept_id']}:{concept.get('source_revision')}:initial-question",
                    )
                else:
                    question_exists = False
                    question = self._generate_question_for_concept(
                        concept,
                        history=history,
                        idempotency_key=f"{batch['batch_id']}:{concept['concept_id']}:{concept.get('source_revision')}:replacement-question",
                    )
                if not question_exists:
                    self.git_writer.write_question(question)
                with self.store.connect() as conn:
                    if batch["purpose"] == "replacement":
                        conn.execute(
                            "UPDATE prepared_questions SET state = 'retired', retired_at = ? WHERE concept_id = ? AND state = 'active'",
                            (clock.now(), concept["concept_id"]),
                        )
                    if not question_exists:
                        self._insert_question(conn, question)
                        for roam_node_id in question.get("connected_roam_node_ids", []):
                            conn.execute(
                                "INSERT OR IGNORE INTO question_roam_dependencies (question_id, roam_node_id) VALUES (?, ?)",
                                (question["question_id"], roam_node_id),
                            )
                    conn.execute(
                        "UPDATE generation_batch_concepts SET status = 'completed', question_id = ? WHERE batch_id = ? AND concept_id = ?",
                        (question["question_id"], batch["batch_id"], concept["concept_id"]),
                    )
            except Exception as exc:
                self.runtime_log.error(
                    "generation.concept.failed",
                    exc,
                    batch_id=batch["batch_id"],
                    purpose=batch["purpose"],
                    concept_id=concept["concept_id"],
                )
                raise
            self.git_writer.write_event("question_activated", {"question": question}, batch["batch_id"])
            self.runtime_log.info(
                "generation.concept.succeeded",
                batch_id=batch["batch_id"],
                purpose=batch["purpose"],
                concept_id=concept["concept_id"],
                question_id=question["question_id"],
                reused_existing_question=question_exists,
            )
        remaining = self.store.one(
            "SELECT COUNT(*) AS pending_count FROM generation_batch_concepts WHERE batch_id = ? AND status != 'completed'",
            (batch["batch_id"],),
        )
        final_status = "completed" if remaining["pending_count"] == 0 else "pending"
        updated_at = clock.now()
        with self.store.connect() as conn:
            conn.execute(
                "UPDATE generation_batches SET status = ?, updated_at = ? WHERE batch_id = ?",
                (final_status, updated_at, batch["batch_id"]),
            )
        concept_statuses = self.store.all(
            "SELECT * FROM generation_batch_concepts WHERE batch_id = ? ORDER BY concept_id",
            (batch["batch_id"],),
        )
        self.git_writer.write_event(
            "generation_batch_completed",
            {
                "batch": {**batch, "status": final_status, "updated_at": updated_at},
                "concepts": concept_statuses,
            },
            batch["batch_id"],
        )
        self.runtime_log.info(
            "generation.batch.succeeded",
            batch_id=batch["batch_id"],
            purpose=batch["purpose"],
            final_status=final_status,
        )

    # Calls the model gateway to build one prepared-question payload for a concept.
    def _generate_question_for_concept(self, concept: Dict, idempotency_key: str, history: List[Dict] = None) -> Dict:
        return self.generator.generate(
            concept=concept,
            source_revision=concept.get("source_revision") or self.git_writer.current_revision(),
            history=history or [],
            evaluator_notes=self._concept_evaluator_notes(concept["concept_id"]),
            connected_notes=self._connected_roam_notes(concept["concept_id"]),
            idempotency_key=idempotency_key,
        )

    # Fetches a prepared question payload and restores its source revision.
    def _question(self, question_id: str) -> Dict:
        question = self.store.one("SELECT * FROM prepared_questions WHERE question_id = ?", (question_id,))
        if not question:
            raise AppError("Question not found")
        payload = loads(question["payload_json"])
        payload["source_revision"] = question["source_revision"]
        return payload

    # Loads the latest active question for a concept, if present.
    def _active_question(self, concept_id: str):
        question = self.store.one(
            "SELECT * FROM prepared_questions WHERE concept_id = ? AND state = 'active' ORDER BY created_at DESC LIMIT 1",
            (concept_id,),
        )
        if not question:
            return None
        return loads(question["payload_json"])

    # Inserts or replaces the active prepared-question projection row.
    def _insert_question(self, conn, question: Dict) -> None:
        conn.execute(
            """
            INSERT OR REPLACE INTO prepared_questions
            (question_id, concept_id, user_question_markdown, hidden_reference_answer,
             hidden_rubric, tested_aspect, variation_type, source_revision, state,
             retry_enqueued_at, created_at, retired_at, provenance_json, payload_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', NULL, ?, NULL, ?, ?)
            """,
            (
                question["question_id"],
                question["primary_concept_id"],
                question["user_question_markdown"],
                question["hidden_reference_answer"],
                question["hidden_rubric"],
                question["tested_aspect"],
                question["variation_type"],
                question.get("source_revision"),
                question["created_at"],
                dumps(question["provenance"]),
                dumps(question),
            ),
        )

    # Queues a replacement question for a concept the instant its question resolves (rated or
    # chat-graded anything but Again) -- reuses the exact singleton-batch primitives every other
    # immediate-regeneration call site already uses (_create_concept, _assign_concept_to_deck,
    # _update_concept), so regeneration is never deferred to session close.
    # Returns the batch so the caller can write its generation_batch_created event once the
    # surrounding `with self.store.connect()` block has closed, matching every other call site's
    # event-after-transaction ordering.
    def _queue_immediate_regeneration(self, conn, now: str, concept_id: str) -> Dict:
        generation_batch = {
            "batch_id": REPLACEMENT_GENERATION_BATCH_ID,
            "purpose": "replacement",
            "deck_id": None,
            "session_id": None,
            "status": "pending",
            "created_at": now,
            "updated_at": now,
        }
        self._upsert_initial_generation_batch(conn, generation_batch, now)
        self._insert_generation_batch_concept(conn, generation_batch["batch_id"], concept_id)
        return generation_batch

    # Builds the singleton batch that queues first questions for newly created concepts.
    def _initial_generation_batch(self, now: str) -> Dict:
        return {
            "batch_id": INITIAL_GENERATION_BATCH_ID,
            "purpose": "initial",
            "deck_id": None,
            "session_id": None,
            "status": "pending",
            "created_at": now,
            "updated_at": now,
        }

    # Creates or reopens the singleton initial batch when a new concept is queued.
    def _upsert_initial_generation_batch(self, conn, batch: Dict, now: str) -> None:
        inserted = conn.execute(
            """
            INSERT OR IGNORE INTO generation_batches
            (batch_id, purpose, deck_id, session_id, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                batch["batch_id"],
                batch["purpose"],
                batch["deck_id"],
                batch["session_id"],
                batch["status"],
                batch["created_at"],
                batch["updated_at"],
            ),
        )
        updated = conn.execute(
            "UPDATE generation_batches SET status = 'pending', updated_at = ? WHERE batch_id = ?",
            (now, batch["batch_id"]),
        )
        self.runtime_log.info(
            "generation.initial_batch_upserted",
            batch_id=batch["batch_id"],
            inserted=inserted.rowcount == 1,
            rows_updated=updated.rowcount,
        )

    # Adds one concept to a generation batch as pending work -- an upsert rather than INSERT OR
    # IGNORE, because the singleton initial-concepts batch reuses the same (batch_id, concept_id)
    # primary key for every concept forever: re-queuing a concept already marked 'completed' there
    # (e.g. a concept edit staling its question, or a changed roam dependency) must actually flip it
    # back to 'pending', not silently no-op.
    def _insert_generation_batch_concept(self, conn, batch_id: str, concept_id: str) -> None:
        inserted = conn.execute(
            """
            INSERT INTO generation_batch_concepts (batch_id, concept_id, status, question_id)
            VALUES (?, ?, 'pending', NULL)
            ON CONFLICT(batch_id, concept_id) DO UPDATE SET status = 'pending', question_id = NULL
            """,
            (batch_id, concept_id),
        )
        self.runtime_log.info(
            "generation.batch_concept_queued",
            batch_id=batch_id,
            concept_id=concept_id,
            inserted=inserted.rowcount == 1,
        )
