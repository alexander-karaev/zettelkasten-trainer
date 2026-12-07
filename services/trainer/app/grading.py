import fcntl
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterator, List, Tuple, cast

from ..contracts import ASSESSMENT_SCHEMA, SCHEDULING_CONTRACT
from ..domain_types import QueueState
from ..ids import new_id
from ..service_health import GRADING
from ..session_queue import advance_to_next, clear_current, current_item, rate_presented
from ..storage import dumps, loads
from . import clock
from .common import (
    AppError,
    _TUTOR_EVALUATION_PENDING_PREDICATE,
    _CHAT_GRADING_PENDING_PREDICATE,
    _CONCEPTS_AWAITING_GRADING_SQL,
)


class GradingMixin:
    """Grading: Finish Concept / Finish Session, background grading of finished sessions, holistic
    evaluation batches, and recording assessments and FSRS scheduling decisions."""

    # Grades one concept's chat-discussed presentation(s) immediately -- "Finish Concept". Folds
    # every not-yet-resolved presentation of this concept so far this session into one assessment
    # (same grouping the old session-close-only holistic evaluator used), but judges whether there's
    # enough to grade at all from only the *last* presentation's reply. Resolves the queue item
    # exactly like a manual rating would (Again -> retry, else -> resolved + immediate
    # regeneration) and advances focus if this was the queue's current item -- or, if the verdict is
    # "ungraded" (the last reply was too sparse/incomplete to judge), leaves scheduling completely
    # untouched, as if the concept had never been presented this time.
    def finish_presentation(self, *, session_id: str, presentation_id: str, idempotency_key: str) -> Dict:
        return self._idempotent(
            "finish_presentation",
            idempotency_key,
            lambda: self._finish_presentation(session_id, presentation_id, idempotency_key),
        )

    def _finish_presentation(self, session_id: str, presentation_id: str, idempotency_key: str) -> Dict:
        presentation = self._presentation(presentation_id)
        if presentation["session_id"] != session_id:
            raise AppError("Presentation does not belong to this session")
        if self._session(session_id)["status"] != "active":
            raise AppError("Session is not active")
        result = self._resolve_presentation_from_chat(
            session_id, presentation["concept_id"], presentation["question_id"], idempotency_key
        )
        # Finishing the last open chat after the queue ran out ends the session. Kept out of
        # _resolve_presentation_from_chat itself, which Finish Session also loops over.
        if not result["session"]["queue_counts"]["has_current"]:
            result["session"] = self._advance_session(session_id, clear_existing_current=False)["session"]
        return result

    # Shared by the live Finish Concept/Finish Session path and the legacy holistic-evaluation
    # drainer: folds every presentation's tutor messages into one answer blob (for full-context
    # grading) and separately isolates the last presentation's alone (for the ungraded-completeness
    # check -- see the "evaluator" system prompt).
    def _flatten_presentation_answers(
        self, session_id: str, question_id: str, presentations: List[Dict]
    ) -> Tuple[List[Dict], str, str]:
        all_messages = []
        for presentation in presentations:
            all_messages.extend(self._tutor_messages(session_id, question_id, presentation["presentation_id"]))
        answer_markdown = "\n\n".join(msg["content"] for msg in all_messages if msg["role"] == "user").strip()
        last_messages = (
            self._tutor_messages(session_id, question_id, presentations[-1]["presentation_id"])
            if presentations
            else []
        )
        last_presentation_answer_markdown = "\n\n".join(
            msg["content"] for msg in last_messages if msg["role"] == "user"
        ).strip()
        return all_messages, answer_markdown, last_presentation_answer_markdown

    # session_closed: grading a finished session in the background -- record the
    # grade and reschedule, but leave the closed session's queue alone and open no next card.
    def _resolve_presentation_from_chat(
        self, session_id: str, concept_id: str, question_id: str, idempotency_key: str, session_closed: bool = False
    ) -> Dict:
        predicate = (
            f"p.session_id = ? AND {_CHAT_GRADING_PENDING_PREDICATE}"
            if session_closed
            else _TUTOR_EVALUATION_PENDING_PREDICATE
        )
        presentations = self.store.all(
            f"""
            SELECT p.* FROM review_presentations p
            WHERE {predicate} AND p.concept_id = ?
            ORDER BY p.shown_at, p.presentation_id
            """,
            (session_id, concept_id),
        )
        if not presentations:
            raise AppError("Nothing to grade yet -- chat with the tutor or rate manually.")
        all_messages, answer_markdown, last_presentation_answer_markdown = self._flatten_presentation_answers(
            session_id, question_id, presentations
        )
        presentation_ids = [p["presentation_id"] for p in presentations]
        idem = f"{idempotency_key}:{concept_id}:finish"

        attempt = self._attempt_by_idempotency_key(idem)
        if attempt:
            with self.store.connect() as conn:
                conn.execute("UPDATE review_attempts SET status = 'pending' WHERE attempt_id = ?", (attempt["attempt_id"],))
            attempt = {**attempt, "status": "pending"}
        else:
            attempt = {
                "attempt_id": new_id(),
                "presentation_id": None,
                "session_id": session_id,
                "concept_id": concept_id,
                "question_id": question_id,
                "idempotency_key": idem,
                "attempt_number": self._next_attempt_number(question_id),
                "answer_markdown": answer_markdown,
                "submitted_at": clock.now(),
                "status": "pending",
            }
            with self.store.connect() as conn:
                self._insert_attempt(conn, attempt)
                for pid in presentation_ids:
                    conn.execute(
                        "INSERT OR IGNORE INTO review_attempt_presentations (attempt_id, presentation_id) VALUES (?, ?)",
                        (attempt["attempt_id"], pid),
                    )
            self.git_writer.write_event(
                "review_attempt_submitted", {"attempt": attempt, "presentation_ids": presentation_ids}, idem
            )

        concept = self._concept(concept_id)
        question = self._question(question_id)
        try:
            assessment = self.evaluator.assess(
                attempt=attempt,
                concept=concept,
                question=question,
                tutor_messages=all_messages,
                prior_attempts=self._attempts_for_question(question_id),
                last_presentation_answer_markdown=last_presentation_answer_markdown,
                attachments=self._evaluator_attachments(all_messages),
                idempotency_key=f"{idem}:assessment",
            )
            decision = None
            label = None
            if assessment.get("verdict") == "graded":
                previous_state = self._latest_schedule_state(concept_id)
                decision = self.scheduler.decide(assessment=assessment, previous_state=previous_state)
                label = assessment["scheduling_signal"]["label"]
        except Exception as exc:
            self._mark_attempt_assessment_failed(attempt, idem, exc)
            raise

        now = clock.now()
        session = self._session(session_id)
        state = cast(QueueState, loads(session["queue_state_json"]))
        item = {"concept_id": concept_id, "question_id": question_id}
        current = current_item(state)
        is_current = bool(current and current["concept_id"] == concept_id and current["question_id"] == question_id)
        retry_enqueued_at = None
        generation_batch = None
        if label is not None:
            retry_enqueued_at = now if label == "Again" else None
        if session_closed:
            next_state = state
        elif label is not None:
            next_state = rate_presented(state, item, label, now)
        elif is_current:
            next_state = clear_current(state)
        else:
            next_state = state  # not current and ungraded -- untouched, exactly as if never shown
        next_presentation = None
        if not session_closed and not current_item(next_state):
            _, next_state = advance_to_next(next_state, now)
            if current_item(next_state):
                next_presentation = {
                    "presentation_id": new_id(),
                    "session_id": session_id,
                    "concept_id": next_state["current"]["concept_id"],
                    "question_id": next_state["current"]["question_id"],
                    "source": next_state["current"]["source"],
                    "status": "presented",
                    "shown_at": now,
                    "answer_revealed_at": None,
                    "closed_at": None,
                }

        with self.store.connect() as conn:
            conn.execute("UPDATE review_attempts SET status = 'assessed' WHERE attempt_id = ?", (attempt["attempt_id"],))
            if label is not None:
                self._insert_assessment(conn, assessment)
                self._insert_decision(conn, decision)
                if retry_enqueued_at:
                    conn.execute(
                        "UPDATE prepared_questions SET retry_enqueued_at = COALESCE(retry_enqueued_at, ?) WHERE question_id = ?",
                        (retry_enqueued_at, question_id),
                    )
                else:
                    conn.execute(
                        "UPDATE prepared_questions SET retry_enqueued_at = NULL WHERE question_id = ?",
                        (question_id,),
                    )
                    generation_batch = self._queue_immediate_regeneration(conn, now, concept_id)
            placeholders = ",".join("?" for _ in presentation_ids)
            conn.execute(
                f"UPDATE review_presentations SET status = 'assessed', closed_at = ? WHERE presentation_id IN ({placeholders})",
                (now, *presentation_ids),
            )
            if next_presentation:
                self._insert_existing_presentation(conn, next_presentation)
            conn.execute(
                """
                UPDATE review_sessions
                SET queue_state_json = ?, updated_at = ?, focused_presentation_id = COALESCE(?, focused_presentation_id)
                WHERE session_id = ?
                """,
                (
                    dumps(next_state),
                    now,
                    next_presentation["presentation_id"] if next_presentation else None,
                    session_id,
                ),
            )
        self.git_writer.write_event(
            "presentation_finished_from_chat",
            {
                "attempt": attempt,
                "verdict": assessment.get("verdict"),
                "assessment": assessment if label is not None else None,
                "decision": decision,
                "presentation_ids": presentation_ids,
                "closed_at": now,
                "retry_enqueued_at": retry_enqueued_at,
                "generation_batch": generation_batch,
                "concept_id": concept_id,
                "next_presentation": next_presentation,
                "queue_state": next_state,
            },
            idem,
        )
        self.runtime_log.info(
            "review_presentation.finished_from_chat",
            session_id=session_id,
            concept_id=concept_id,
            question_id=question_id,
            attempt_id=attempt["attempt_id"],
            verdict=assessment.get("verdict"),
            label=label,
            presentation_count=len(presentation_ids),
        )
        return {
            "verdict": assessment.get("verdict"),
            "label": label,
            "session": self._session_response(session_id)["session"],
        }

    # Replaces both complete_session and stop_session: always allowed (no "queues must be empty"
    # precondition), finishes every presentation that actually has chat signal via the same path as
    # Finish Concept, and leaves anything genuinely untouched (never opened, never rated) exactly
    # where it was for next time.
    def finish_session(self, *, session_id: str, idempotency_key: str) -> Dict:
        return self._idempotent(
            "finish_session",
            idempotency_key,
            lambda: self._finish_session(session_id, idempotency_key),
        )

    def _finish_session(self, session_id: str, idempotency_key: str) -> Dict:
        session = self._session(session_id)
        if session["status"] != "active":
            self.runtime_log.info(
                "review_session.finish_replayed", session_id=session_id, existing_status=session["status"]
            )
            return {"session": self._session_response(session_id)["session"]}
        self._wait_for_session_tutor_jobs(session_id)
        # Closing is immediate; the chats are graded afterwards in the background,
        # so the user isn't left waiting on the model. Until graded, those concepts count as
        # neither due nor rescheduled.
        grading_concept_count = self.store.one(
            f"""
            SELECT COUNT(DISTINCT p.concept_id) AS count
            FROM review_presentations p
            WHERE p.session_id = ? AND {_CHAT_GRADING_PENDING_PREDICATE}
            """,
            (session_id,),
        )["count"]
        now = clock.now()
        session = self._session(session_id)
        state = cast(QueueState, loads(session["queue_state_json"]))
        with self.store.connect() as conn:
            self._mark_unresolved_retries(conn, state, now)
            updated = conn.execute(
                "UPDATE review_sessions SET status = 'completed', updated_at = ? WHERE session_id = ?",
                (now, session_id),
            )
        closed = self._session(session_id)
        self.git_writer.write_event(
            "review_session_completed", {"session": {**closed, "queue_state": state}}, idempotency_key
        )
        self.runtime_log.info(
            "review_session.finished",
            session_id=session_id,
            deck_id=session["deck_id"],
            rows_updated=updated.rowcount,
            grading_concept_count=grading_concept_count,
            ordinary_count=len(state.get("ordinary", [])),
            retry_count=len(state.get("retries", [])),
        )
        if grading_concept_count:
            self._start_grading_thread()
        return {"session": self._session_response(session_id)["session"], "grading_concept_count": grading_concept_count}

    def _start_grading_thread(self) -> None:
        if self.grade_in_background:
            threading.Thread(target=self._grade_finished_sessions_logged, daemon=True).start()
        else:
            self.grade_finished_sessions()

    def _grade_finished_sessions_logged(self) -> None:
        try:
            self.grade_finished_sessions()
        except Exception as exc:  # recorded as a GRADING problem already; just don't lose the trace
            self.runtime_log.error("grading.background_failed", exc)

    # Grades the chat of every finished session that still has some ungraded. Runs
    # in a background thread right after Finish Session, on every worker cycle (picking up whatever
    # a restart interrupted), and on Retry. Any failure opens a GRADING problem, which blocks the
    # app until a later run grades everything; ungraded leftovers are never silently dropped.
    def grade_finished_sessions(self) -> Dict:
        with self._grading_lock() as acquired:
            if not acquired:
                return {"graded": [], "busy": True}
            pending = self.store.all(_CONCEPTS_AWAITING_GRADING_SQL)
            graded = []
            failures = []
            for item in pending:
                try:
                    result = self._resolve_presentation_from_chat(
                        item["session_id"],
                        item["concept_id"],
                        item["question_id"],
                        f"grade-{item['session_id']}",
                        session_closed=True,
                    )
                except Exception as exc:
                    title = (self.store.one("SELECT title FROM concepts WHERE concept_id = ?", (item["concept_id"],)) or {}).get(
                        "title", item["concept_id"]
                    )
                    failures.append(f"{title}: {exc}")
                    self.runtime_log.error("grading.concept_failed", exc, **item)
                    continue
                graded.append({"concept_id": item["concept_id"], "verdict": result["verdict"], "label": result["label"]})
            if failures:
                self.service_health.record_failure(GRADING, "Couldn't grade " + "; ".join(failures))
            else:
                self.service_health.record_success(GRADING)
            self.runtime_log.info("grading.finished", graded_count=len(graded), failed_count=len(failures))
            return {"graded": graded, "failed": len(failures)}

    # One grader at a time across the API process and worker runs, so a concept is never graded
    # twice. Non-blocking: whoever finds it held just skips, since the holder grades everything.
    @contextmanager
    def _grading_lock(self) -> Iterator[bool]:
        with open(Path(self.store.db_path).parent / "grading.lock", "a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    # Worker entry point: holistically evaluates every pending concept in every open batch.
    def process_evaluation_batches(self) -> Dict:
        self.runtime_log.info("evaluation.process.started")
        batches = self.store.all(
            """
            SELECT DISTINCT b.*
            FROM evaluation_batches b
            LEFT JOIN evaluation_batch_concepts c ON c.batch_id = b.batch_id
            WHERE b.status IN ('pending', 'running') OR c.status = 'pending'
            ORDER BY b.created_at
            """
        )
        self.runtime_log.info("evaluation.process.loaded", batch_count=len(batches))
        processed = []
        try:
            for batch in batches:
                self._process_evaluation_batch(batch)
                processed.append(batch["batch_id"])
        except Exception as exc:
            self.runtime_log.error("evaluation.process.failed", exc, processed_batches=processed)
            raise
        self.runtime_log.info("evaluation.process.succeeded", processed_batches=processed)
        return {"processed_batches": processed}

    # Evaluates every pending concept in one batch, then marks the batch completed/pending.
    def _process_evaluation_batch(self, batch: Dict) -> None:
        now = clock.now()
        with self.store.connect() as conn:
            conn.execute(
                "UPDATE evaluation_batches SET status = 'running', updated_at = ? WHERE batch_id = ?",
                (now, batch["batch_id"]),
            )
        items = self.store.all(
            "SELECT * FROM evaluation_batch_concepts WHERE batch_id = ? AND status = 'pending' ORDER BY concept_id",
            (batch["batch_id"],),
        )
        self.runtime_log.info(
            "evaluation.batch.started",
            batch_id=batch["batch_id"],
            session_id=batch["session_id"],
            pending_concept_count=len(items),
        )
        outcomes = []
        for item in items:
            # Re-check because another worker may have completed this item after the pending-list read.
            existing = self.store.one(
                "SELECT * FROM evaluation_batch_concepts WHERE batch_id = ? AND concept_id = ? AND status = 'completed'",
                (batch["batch_id"], item["concept_id"]),
            )
            if existing:
                continue
            outcomes.append(self._evaluate_concept_holistically(batch, item))
        remaining = self.store.one(
            "SELECT COUNT(*) AS pending_count FROM evaluation_batch_concepts WHERE batch_id = ? AND status != 'completed'",
            (batch["batch_id"],),
        )
        final_status = "completed" if remaining["pending_count"] == 0 else "pending"
        updated_at = clock.now()
        with self.store.connect() as conn:
            conn.execute(
                "UPDATE evaluation_batches SET status = ?, updated_at = ? WHERE batch_id = ?",
                (final_status, updated_at, batch["batch_id"]),
            )
        self.git_writer.write_event(
            "evaluation_batch_completed",
            {"batch": {**batch, "status": final_status, "updated_at": updated_at}, "outcomes": outcomes},
            batch["batch_id"],
        )
        self.runtime_log.info(
            "evaluation.batch.succeeded",
            batch_id=batch["batch_id"],
            session_id=batch["session_id"],
            final_status=final_status,
        )

    # Folds every tutor-only presentation of one concept in one session into a single holistic
    # attempt, evaluator call, and schedule decision -- the deliberate departure from "every
    # attempt is scheduled separately" for concepts that were never manually rated.
    def _evaluate_concept_holistically(self, batch: Dict, item: Dict) -> Dict:
        session_id, concept_id, question_id = batch["session_id"], item["concept_id"], item["question_id"]
        presentations = self.store.all(
            f"""
            SELECT p.* FROM review_presentations p
            WHERE {_TUTOR_EVALUATION_PENDING_PREDICATE} AND p.concept_id = ?
            ORDER BY p.shown_at, p.presentation_id
            """,
            (session_id, concept_id),
        )
        all_messages, answer_markdown, last_presentation_answer_markdown = self._flatten_presentation_answers(
            session_id, question_id, presentations
        )
        presentation_ids = [p["presentation_id"] for p in presentations]
        idem = f"{batch['batch_id']}:{concept_id}:holistic"

        attempt = self._attempt_by_idempotency_key(idem)
        if attempt:
            with self.store.connect() as conn:
                conn.execute("UPDATE review_attempts SET status = 'pending' WHERE attempt_id = ?", (attempt["attempt_id"],))
            attempt = {**attempt, "status": "pending"}
        else:
            attempt = {
                "attempt_id": new_id(),
                "presentation_id": None,
                "session_id": session_id,
                "concept_id": concept_id,
                "question_id": question_id,
                "idempotency_key": idem,
                "attempt_number": self._next_attempt_number(question_id),
                "answer_markdown": answer_markdown,
                "submitted_at": clock.now(),
                "status": "pending",
            }
            with self.store.connect() as conn:
                self._insert_attempt(conn, attempt)
                for presentation_id in presentation_ids:
                    conn.execute(
                        "INSERT OR IGNORE INTO review_attempt_presentations (attempt_id, presentation_id) VALUES (?, ?)",
                        (attempt["attempt_id"], presentation_id),
                    )
            self.git_writer.write_event(
                "review_attempt_submitted",
                {"attempt": attempt, "presentation_ids": presentation_ids},
                idem,
            )
        concept = self._concept(concept_id)
        question = self._question(question_id)
        self.runtime_log.info(
            "evaluation.concept_assessment_started",
            batch_id=batch["batch_id"],
            session_id=session_id,
            concept_id=concept_id,
            question_id=question_id,
            attempt_id=attempt["attempt_id"],
            presentation_count=len(presentation_ids),
            transcript_length=len(answer_markdown),
        )
        try:
            assessment = self.evaluator.assess(
                attempt=attempt,
                concept=concept,
                question=question,
                tutor_messages=all_messages,
                prior_attempts=self._attempts_for_question(question_id),
                last_presentation_answer_markdown=last_presentation_answer_markdown,
                attachments=self._evaluator_attachments(all_messages),
                idempotency_key=f"{idem}:assessment",
            )
            # A legacy pending row (from before the ungraded verdict existed) can still land here on
            # a deployment where new work no longer creates these batches -- degrade the same way the
            # live finish-presentation path does: no schedule change, just close it out.
            if assessment.get("verdict") == "ungraded":
                now = clock.now()
                with self.store.connect() as conn:
                    conn.execute("UPDATE review_attempts SET status = 'assessed' WHERE attempt_id = ?", (attempt["attempt_id"],))
                    if presentation_ids:
                        placeholders = ",".join("?" for _ in presentation_ids)
                        conn.execute(
                            f"UPDATE review_presentations SET status = 'assessed', closed_at = ? WHERE presentation_id IN ({placeholders})",
                            (now, *presentation_ids),
                        )
                    conn.execute(
                        """
                        UPDATE evaluation_batch_concepts SET status = 'completed'
                        WHERE batch_id = ? AND concept_id = ?
                        """,
                        (batch["batch_id"], concept_id),
                    )
                self.runtime_log.info(
                    "evaluation.concept_assessment_ungraded",
                    batch_id=batch["batch_id"],
                    session_id=session_id,
                    concept_id=concept_id,
                    attempt_id=attempt["attempt_id"],
                )
                return {
                    "concept_id": concept_id,
                    "question_id": question_id,
                    "attempt_id": attempt["attempt_id"],
                    "presentation_ids": presentation_ids,
                    "label": None,
                    "retry_enqueued_at": None,
                }
            previous_state = self._latest_schedule_state(concept_id)
            decision = self.scheduler.decide(assessment=assessment, previous_state=previous_state)
        except Exception as exc:
            self._mark_attempt_assessment_failed(attempt, idem, exc)
            raise
        label = assessment["scheduling_signal"]["label"]
        retry_enqueued_at = clock.now() if label == "Again" else None
        generation_batch = None
        with self.store.connect() as conn:
            self._insert_assessment(conn, assessment)
            self._insert_decision(conn, decision)
            conn.execute("UPDATE review_attempts SET status = 'assessed' WHERE attempt_id = ?", (attempt["attempt_id"],))
            if presentation_ids:
                placeholders = ",".join("?" for _ in presentation_ids)
                conn.execute(
                    f"""
                    UPDATE review_presentations SET status = 'assessed', closed_at = ?
                    WHERE presentation_id IN ({placeholders})
                    """,
                    (retry_enqueued_at or clock.now(), *presentation_ids),
                )
            if retry_enqueued_at:
                conn.execute(
                    "UPDATE prepared_questions SET retry_enqueued_at = COALESCE(retry_enqueued_at, ?) WHERE question_id = ?",
                    (retry_enqueued_at, question_id),
                )
            else:
                # A non-Again holistic verdict is authoritative: clear any retry marker that
                # _mark_unresolved_retries set at session-stop time (the queue had no way to know
                # the concept would later resolve, since the user stopped mid-conversation without
                # ever advancing past the live grade). Without this, a stale marker would make the
                # concept resurface as an immediately-eligible retry despite a fresh non-Again
                # schedule decision saying it isn't due again for days.
                conn.execute(
                    "UPDATE prepared_questions SET retry_enqueued_at = NULL WHERE question_id = ?",
                    (question_id,),
                )
                generation_batch = self._queue_immediate_regeneration(conn, clock.now(), concept_id)
            conn.execute(
                """
                UPDATE evaluation_batch_concepts
                SET status = 'completed', attempt_id = ?, assessment_id = ?, decision_id = ?
                WHERE batch_id = ? AND concept_id = ?
                """,
                (attempt["attempt_id"], assessment["assessment_id"], decision["decision_id"], batch["batch_id"], concept_id),
            )
        self.git_writer.write_event("assessment_recorded", {"assessment": assessment}, idem)
        self.git_writer.write_event("schedule_decided", {"decision": decision}, idem)
        if generation_batch:
            self.git_writer.write_event(
                "generation_batch_created", {"batch": generation_batch, "concept_ids": [concept_id]}, idem
            )
        self.runtime_log.info(
            "evaluation.concept_assessment_succeeded",
            batch_id=batch["batch_id"],
            session_id=session_id,
            concept_id=concept_id,
            attempt_id=attempt["attempt_id"],
            assessment_id=assessment["assessment_id"],
            decision_id=decision["decision_id"],
            label=label,
        )
        return {
            "concept_id": concept_id,
            "question_id": question_id,
            "attempt_id": attempt["attempt_id"],
            "assessment_id": assessment["assessment_id"],
            "decision_id": decision["decision_id"],
            "presentation_ids": presentation_ids,
            "label": label,
            "retry_enqueued_at": retry_enqueued_at,
        }

    # Marks an attempt as failed after evaluator/scheduler failure, leaving the current question active.
    def _mark_attempt_assessment_failed(self, attempt: Dict, idempotency_key: str, exc: Exception) -> None:
        failed_attempt = {**attempt, "status": "assessment_failed"}
        with self.store.connect() as conn:
            updated = conn.execute(
                "UPDATE review_attempts SET status = 'assessment_failed' WHERE attempt_id = ?",
                (attempt["attempt_id"],),
            )
        self.git_writer.write_event(
            "review_attempt_assessment_failed",
            {"attempt": failed_attempt, "error": str(exc)},
            idempotency_key,
        )
        self.runtime_log.error(
            "review_attempt.assessment_failed",
            exc,
            session_id=attempt["session_id"],
            concept_id=attempt["concept_id"],
            question_id=attempt["question_id"],
            attempt_id=attempt["attempt_id"],
            rows_updated=updated.rowcount,
        )

    # Running evaluator ledger: most recent diagnoses for this concept, across all past sessions.
    # Manual ratings are interleaved chronologically (their real label is still useful context) but
    # don't count against `limit` -- their diagnosis is always a fixed placeholder (_manual_assessment),
    # not real signal, so they must not crowd out actual evaluator-graded notes.
    def _concept_evaluator_notes(self, concept_id: str, limit: int = 5) -> List[Dict]:
        rows = self.store.all(
            """
            SELECT assessed_at, scheduling_signal_json, diagnosis_json, provenance_json
            FROM assessments
            WHERE concept_id = ?
            ORDER BY assessed_at DESC
            """,
            (concept_id,),
        )
        notes = []
        evaluator_count = 0
        for row in rows:
            if evaluator_count >= limit:
                break
            notes.append(
                {
                    "assessed_at": row["assessed_at"],
                    "label": loads(row["scheduling_signal_json"])["label"],
                    "diagnosis": loads(row["diagnosis_json"]),
                }
            )
            if loads(row["provenance_json"])["provider"] != "manual":
                evaluator_count += 1
        return notes

    # Loads the most recent scheduler state for a concept.
    def _latest_schedule_state(self, concept_id: str) -> Dict:
        row = self.store.one(
            "SELECT next_state_json FROM schedule_decisions WHERE concept_id = ? ORDER BY decided_at DESC, decision_id DESC LIMIT 1",
            (concept_id,),
        )
        return loads(row["next_state_json"], {}) if row else {}

    # Builds an assessment payload directly from an explicit user rating.
    def _manual_assessment(self, attempt: Dict, label: str, rating: int, now: str) -> Dict:
        return {
            "schema": ASSESSMENT_SCHEMA,
            "assessment_id": new_id(),
            "attempt_id": attempt["attempt_id"],
            "concept_id": attempt["concept_id"],
            "question_id": attempt["question_id"],
            "assessed_at": now,
            "user_feedback_markdown": f"Manual rating: {label}.",
            "diagnosis": {
                "demonstrated": ["user supplied a manual recall rating"],
                "gaps": [] if label != "Again" else ["user marked the prompt for retry"],
                "next_focus": "retry this prompt" if label == "Again" else "continue spaced review",
            },
            "confidence": 1.0,
            "scheduling_signal": {
                "contract": SCHEDULING_CONTRACT,
                "rating": rating,
                "label": label,
            },
            "provenance": {
                "provider": "manual",
                "model": "user-rating",
                "prompt_revision": "manual-rating/v1",
                "request_hash": f"manual:{attempt['attempt_id']}",
                "response_hash": f"manual:{label}",
            },
        }

    # Inserts an assessment projection row for a reviewed attempt.
    def _insert_assessment(self, conn, assessment: Dict) -> None:
        conn.execute(
            """
            INSERT INTO assessments
            (assessment_id, attempt_id, concept_id, question_id, assessed_at, user_feedback_markdown,
             diagnosis_json, confidence, scheduling_signal_json, provenance_json, payload_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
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
            ),
        )

    # Inserts a scheduler decision projection row for an assessment.
    def _insert_decision(self, conn, decision: Dict) -> None:
        conn.execute(
            """
            INSERT INTO schedule_decisions
            (decision_id, assessment_id, concept_id, scheduler, scheduler_config_revision,
             previous_state_json, next_state_json, next_due_at, decided_at, payload_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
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
            ),
        )
