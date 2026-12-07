import threading
import time
from typing import Dict, Iterable, List, Optional

from ..contracts import TUTOR_GRADE_SCHEMA, validate_tutor_grade
from ..ids import new_id
from ..storage import dumps, loads
from ..tutor import TUTOR_HISTORY_WINDOW
from . import clock
from .common import AppError


class TutorChatMixin:
    """The tutor chat attached to one presented question: streamed replies run as background jobs,
    plus the live tentative grade the tutor emits."""

    # Starts or resumes a background tutor job, then streams its persisted progress.
    def tutor_stream(
        self,
        *,
        session_id: str,
        message: str,
        idempotency_key: str,
        presentation_id: Optional[str] = None,
        attachments: Optional[List[Dict]] = None,
    ) -> Iterable[Dict]:
        response = self._idempotent(
            "tutor_stream",
            idempotency_key,
            lambda: {"job": self._create_tutor_job(session_id, message, idempotency_key, presentation_id, attachments)},
        )
        return self._follow_tutor_job(response["job"]["job_id"])

    # Persists a tutor request and launches the model stream outside the request path.
    def _create_tutor_job(
        self,
        session_id: str,
        message: str,
        idempotency_key: str,
        expected_presentation_id: Optional[str] = None,
        attachments: Optional[List[Dict]] = None,
    ) -> Dict:
        if self._session(session_id)["status"] != "active":
            raise AppError("Session is not active")
        presentation = self._focused_presentation(session_id, expected_presentation_id=expected_presentation_id)
        question = self._question(presentation["question_id"])
        stored = self._store_attachments(attachments)
        user_message = self._record_tutor_message(
            presentation_id=presentation["presentation_id"],
            session_id=session_id,
            question_id=question["question_id"],
            role="user",
            content=message,
            provenance={},
            attachments=stored,
        )
        self.runtime_log.info(
            "tutor.message_recorded",
            session_id=session_id,
            presentation_id=presentation["presentation_id"],
            question_id=question["question_id"],
            message_id=user_message["message_id"],
            role="user",
            content_length=len(message),
        )
        assistant_message = self._record_tutor_message(
            presentation_id=presentation["presentation_id"],
            session_id=session_id,
            question_id=question["question_id"],
            role="assistant",
            content="",
            provenance={"status": "running"},
        )
        now = clock.now()
        job = {
            "job_id": new_id(),
            "presentation_id": presentation["presentation_id"],
            "session_id": session_id,
            "question_id": question["question_id"],
            "user_message_id": user_message["message_id"],
            "assistant_message_id": assistant_message["message_id"],
            "idempotency_key": idempotency_key,
            "status": "running",
            "error": None,
            "created_at": now,
            "updated_at": now,
            "completed_at": None,
        }
        with self.store.connect() as conn:
            conn.execute(
                """
                INSERT INTO tutor_jobs
                (job_id, presentation_id, session_id, question_id, user_message_id, assistant_message_id,
                 idempotency_key, status, error, created_at, updated_at, completed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'running', NULL, ?, ?, NULL)
                """,
                (
                    job["job_id"],
                    job["presentation_id"],
                    job["session_id"],
                    job["question_id"],
                    job["user_message_id"],
                    job["assistant_message_id"],
                    idempotency_key,
                    now,
                    now,
                ),
            )
        self.git_writer.write_event("tutor_message_recorded", {"messages": [user_message]}, idempotency_key)
        self.runtime_log.info(
            "tutor.job.started",
            session_id=session_id,
            presentation_id=presentation["presentation_id"],
            question_id=question["question_id"],
            job_id=job["job_id"],
            user_message_id=user_message["message_id"],
            assistant_message_id=assistant_message["message_id"],
        )
        self._start_tutor_thread(job["job_id"])
        return job

    # Starts one daemon worker per tutor job so request disconnects do not cancel generation.
    def _start_tutor_thread(self, job_id: str) -> None:
        if job_id in self._tutor_threads and self._tutor_threads[job_id].is_alive():
            return
        thread = threading.Thread(target=self._run_tutor_job, args=(job_id,), daemon=True)
        self._tutor_threads[job_id] = thread
        thread.start()

    # Runs a tutor model stream and persists each visible delta into the assistant message.
    def _run_tutor_job(self, job_id: str) -> None:
        job = self._tutor_job(job_id)
        presentation = self._presentation(job["presentation_id"])
        question = self._question(job["question_id"])
        concept = self._concept(presentation["concept_id"])
        messages = [
            message
            for message in self._tutor_messages(job["session_id"], job["question_id"], job["presentation_id"])
            if message["message_id"] != job["assistant_message_id"]
        ]
        concept_history = self._concept_tutor_history(concept["concept_id"], job["presentation_id"])
        prior_attempts = self._attempts_for_question(job["question_id"])
        evaluator_notes = self._concept_evaluator_notes(concept["concept_id"])
        attachments = self._windowed_attachment_payloads(messages, job["user_message_id"], TUTOR_HISTORY_WINDOW)
        completed = None
        try:
            for event in self.tutor.stream_reply(
                concept=concept,
                question=question,
                messages=messages,
                concept_history=concept_history,
                prior_attempts=prior_attempts,
                evaluator_notes=evaluator_notes,
                attachments=attachments,
                idempotency_key=job["idempotency_key"],
            ):
                if event["type"] == "text_delta":
                    self._append_tutor_delta(job, event["text"])
                elif event["type"] == "message_completed":
                    completed = event
            if completed:
                if completed.get("grade"):
                    self._record_tutor_grade(job, presentation, completed["grade"])
                self._complete_tutor_job(job, completed)
        except Exception as exc:
            self._fail_tutor_job(job, exc)

    # Persists a new tutor_grades row + Git event only when the live rating actually changes.
    def _record_tutor_grade(self, job: Dict, presentation: Dict, grade: Dict) -> Dict:
        latest = self._latest_tutor_grade(presentation["presentation_id"])
        if latest and latest["rating"] == grade["rating"]:
            return latest
        record = {
            "schema": TUTOR_GRADE_SCHEMA,
            "grade_id": new_id(),
            "presentation_id": presentation["presentation_id"],
            "session_id": job["session_id"],
            "concept_id": presentation["concept_id"],
            "question_id": job["question_id"],
            "tutor_job_id": job["job_id"],
            "rating": grade["rating"],
            "label": grade["label"],
            "rationale_markdown": grade.get("rationale_markdown", ""),
            "created_at": clock.now(),
            "provenance": grade.get("provenance", {}),
        }
        validate_tutor_grade(record)
        with self.store.connect() as conn:
            conn.execute(
                """
                INSERT INTO tutor_grades
                (grade_id, presentation_id, session_id, concept_id, question_id, tutor_job_id,
                 rating, label, rationale_markdown, created_at, provenance_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["grade_id"],
                    record["presentation_id"],
                    record["session_id"],
                    record["concept_id"],
                    record["question_id"],
                    record["tutor_job_id"],
                    record["rating"],
                    record["label"],
                    record["rationale_markdown"],
                    record["created_at"],
                    dumps(record["provenance"]),
                ),
            )
        self.git_writer.write_event("tutor_grade_recorded", {"grade": record}, f"{job['job_id']}:grade")
        return record

    # Fetches the presentation's current tentative tutor grade, if any.
    def _latest_tutor_grade(self, presentation_id: str) -> Optional[Dict]:
        row = self.store.one(
            "SELECT * FROM tutor_grades WHERE presentation_id = ? ORDER BY created_at DESC, grade_id DESC LIMIT 1",
            (presentation_id,),
        )
        if not row:
            return None
        return {
            **row,
            "provenance": loads(row.get("provenance_json"), {}),
        }

    # Streams newly persisted assistant text until the background tutor job finishes.
    def _follow_tutor_job(self, job_id: str) -> Iterable[Dict]:
        sent_length = 0
        yield {"type": "job_started", "job_id": job_id}
        while True:
            job = self._tutor_job(job_id)
            message = self._message(job["assistant_message_id"])
            content = message["content"]
            if len(content) > sent_length:
                delta = content[sent_length:]
                sent_length = len(content)
                yield {"type": "text_delta", "text": delta, "job_id": job_id}
            if job["status"] == "completed":
                yield {
                    "type": "message_completed",
                    "text": content,
                    "job_id": job_id,
                    "provenance": loads(message["provenance_json"]),
                    "grade": self._latest_tutor_grade(job["presentation_id"]),
                }
                return
            if job["status"] == "failed":
                yield {"type": "error", "error": job["error"] or "Tutor job failed", "job_id": job_id}
                return
            time.sleep(0.05)

    # Appends one streamed chunk to the persisted assistant message for live refocus.
    def _append_tutor_delta(self, job: Dict, text: str) -> None:
        with self.store.connect() as conn:
            conn.execute(
                "UPDATE tutor_messages SET content = content || ? WHERE message_id = ?",
                (text, job["assistant_message_id"]),
            )
            conn.execute(
                "UPDATE tutor_jobs SET updated_at = ? WHERE job_id = ?",
                (clock.now(), job["job_id"]),
            )

    # Marks a tutor job complete and records the durable assistant message event.
    def _complete_tutor_job(self, job: Dict, completed: Dict) -> None:
        now = clock.now()
        provenance = completed.get("provenance", {})
        with self.store.connect() as conn:
            conn.execute(
                "UPDATE tutor_messages SET content = ?, provenance_json = ? WHERE message_id = ?",
                (completed["text"], dumps(provenance), job["assistant_message_id"]),
            )
        assistant_message = self._message_response(self._message(job["assistant_message_id"]))
        self.git_writer.write_event(
            "tutor_message_recorded",
            {"messages": [assistant_message]},
            job["idempotency_key"],
        )
        with self.store.connect() as conn:
            conn.execute(
                """
                UPDATE tutor_jobs
                SET status = 'completed', updated_at = ?, completed_at = ?
                WHERE job_id = ?
                """,
                (now, now, job["job_id"]),
            )
        self.runtime_log.info(
            "tutor.job.completed",
            session_id=job["session_id"],
            presentation_id=job["presentation_id"],
            question_id=job["question_id"],
            job_id=job["job_id"],
            assistant_message_id=job["assistant_message_id"],
            content_length=len(completed["text"]),
        )

    # Marks a tutor job failed while preserving the user message and empty assistant row.
    def _fail_tutor_job(self, job: Dict, exc: Exception) -> None:
        with self.store.connect() as conn:
            conn.execute(
                "UPDATE tutor_jobs SET status = 'failed', error = ?, updated_at = ? WHERE job_id = ?",
                (str(exc), clock.now(), job["job_id"]),
            )
        self.runtime_log.error(
            "tutor.job.failed",
            exc,
            session_id=job["session_id"],
            presentation_id=job["presentation_id"],
            question_id=job["question_id"],
            job_id=job["job_id"],
        )

    # Waits for open tutor streams so session-close evaluation sees complete transcripts. Only
    # jobs still "running" block the close -- a job that already settled to "failed" (e.g. a
    # transient model-gateway outage) is done, not open, and must not prevent the session from
    # ever being stopped or completed again. An earlier version raised on any historical failed
    # job regardless of recency, permanently stranding a session in "active" the moment any one
    # tutor reply ever failed.
    def _wait_for_session_tutor_jobs(self, session_id: str, timeout_seconds: float = 30.0) -> None:
        deadline = time.monotonic() + timeout_seconds
        while True:
            running = self.store.all(
                "SELECT job_id FROM tutor_jobs WHERE session_id = ? AND status = 'running'",
                (session_id,),
            )
            if not running:
                return
            if time.monotonic() >= deadline:
                raise AppError("Tutor jobs are still running")
            time.sleep(0.05)

    # Loads tutor messages for a session/question transcript.
    def _tutor_messages(self, session_id: str, question_id: str, presentation_id: str = None) -> List[Dict]:
        if presentation_id:
            rows = self.store.all(
                "SELECT * FROM tutor_messages WHERE presentation_id = ? ORDER BY created_at",
                (presentation_id,),
            )
            return [self._message_response(row) for row in rows]
        rows = self.store.all(
            "SELECT * FROM tutor_messages WHERE session_id = ? AND question_id = ? ORDER BY created_at",
            (session_id, question_id),
        )
        return [self._message_response(row) for row in rows]

    # Fetches a persisted tutor message by ID.
    def _message(self, message_id: str) -> Dict:
        message = self.store.one("SELECT * FROM tutor_messages WHERE message_id = ?", (message_id,))
        if not message:
            raise AppError("Tutor message not found")
        return message

    # Restores a tutor message's provenance JSON and attachment refs into its API/event payload.
    def _message_response(self, message: Dict) -> Dict:
        return {
            **message,
            "provenance": loads(message.get("provenance_json"), {}),
            "attachments": self._attachments_for_message_id(message["message_id"]),
        }

    # Fetches the newest background tutor job for a presentation, if any.
    def _latest_tutor_job(self, presentation_id: str) -> Dict:
        return self.store.one(
            """
            SELECT * FROM tutor_jobs
            WHERE presentation_id = ?
            ORDER BY created_at DESC, job_id DESC
            LIMIT 1
            """,
            (presentation_id,),
        )

    # Fetches a background tutor job or raises an application-level not-found error.
    def _tutor_job(self, job_id: str) -> Dict:
        job = self.store.one("SELECT * FROM tutor_jobs WHERE job_id = ?", (job_id,))
        if not job:
            raise AppError("Tutor job not found")
        return job

    # Loads older same-concept tutor messages for compact tutor memory.
    def _concept_tutor_history(self, concept_id: str, excluded_presentation_id: str) -> List[Dict]:
        rows = self.store.all(
            """
            SELECT m.*
            FROM tutor_messages m
            JOIN review_presentations p ON p.presentation_id = m.presentation_id
            WHERE p.concept_id = ? AND p.presentation_id != ?
            ORDER BY m.created_at
            """,
            (concept_id, excluded_presentation_id),
        )
        return [self._message_response(row) for row in rows]

    # Persists one tutor message row (plus zero or more attachments) and returns its API payload.
    def _record_tutor_message(
        self,
        *,
        presentation_id: str,
        session_id: str,
        question_id: str,
        role: str,
        content: str,
        provenance: Dict,
        attachments: Optional[List[Dict]] = None,
    ) -> Dict:
        attachments = attachments or []
        message = {
            "message_id": new_id(),
            "presentation_id": presentation_id,
            "session_id": session_id,
            "question_id": question_id,
            "role": role,
            "content": content,
            "created_at": clock.now(),
            "provenance": provenance,
            "attachments": attachments,
        }
        with self.store.connect() as conn:
            conn.execute(
                """
                INSERT INTO tutor_messages
                (message_id, presentation_id, session_id, question_id, role, content, created_at, provenance_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message["message_id"],
                    presentation_id,
                    session_id,
                    question_id,
                    role,
                    content,
                    message["created_at"],
                    dumps(provenance),
                ),
            )
            self._insert_message_attachments(conn, message["message_id"], attachments)
        return message
