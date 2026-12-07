import threading
import time
from typing import Dict, Iterable, List, Optional

from ..ids import new_id
from ..storage import dumps, loads
from ..concept_capture import CONCEPT_CHAT_HISTORY_WINDOW
from . import clock
from .common import AppError


class ConceptChatsMixin:
    """Concept chats: the singleton chat for drafting a new concept or editing an existing one."""

    # --- Concept-capture chat: a standalone, non-review-session conversation with the tutor used
    # to draft a new concept (optionally from a discussed image) before the user saves it. ---

    # Creates a persisted concept-capture chat once per idempotency key. Global singleton:
    # rejected if a chat is already active -- the caller must save or discard it
    # first. editing_concept_id is set only by start_concept_edit_chat (the target is already known
    # then); always None for a from-scratch draft.
    def create_concept_chat(
        self, *, deck_id: Optional[str], idempotency_key: str, editing_concept_id: Optional[str] = None
    ) -> Dict:
        return self._idempotent(
            "create_concept_chat",
            idempotency_key,
            lambda: self._create_concept_chat(deck_id, idempotency_key, editing_concept_id),
        )

    def _create_concept_chat(
        self, deck_id: Optional[str], idempotency_key: str, editing_concept_id: Optional[str] = None
    ) -> Dict:
        if deck_id:
            self._deck(deck_id)
        existing = self.store.one("SELECT chat_id FROM concept_chats WHERE status = 'active'")
        if existing:
            raise AppError("A concept chat is already active -- save or discard it first.")
        now = clock.now()
        chat = {
            "chat_id": new_id(),
            "deck_id": deck_id,
            "status": "active",
            "concept_id": None,
            "editing_concept_id": editing_concept_id,
            "created_at": now,
            "updated_at": now,
        }
        self.git_writer.write_event("concept_chat_created", {"chat": chat}, idempotency_key)
        with self.store.connect() as conn:
            conn.execute(
                """
                INSERT INTO concept_chats
                (chat_id, deck_id, status, concept_id, editing_concept_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (chat["chat_id"], chat["deck_id"], chat["status"], None, editing_concept_id, now, now),
            )
        return {"chat": chat}

    # The sole source of truth for "what's the current concept chat" -- the
    # frontend re-asks this on load and after every save/discard, rather than trusting a cached
    # chat_id, which is what makes the reset-on-conclude guarantee airtight.
    def get_current_concept_chat(self) -> Dict:
        chat = self.store.one("SELECT * FROM concept_chats WHERE status = 'active'")
        return {"chat": chat, "messages": self._concept_chat_messages(chat["chat_id"]) if chat else []}

    # Concludes the current active chat -- no-op (returns None) if none is active, so callers that
    # don't know whether a chat was involved (e.g. a plain Manual-tab save) can call this
    # unconditionally. expected_chat_id, if given, must match the currently-active chat (guards
    # against a stale frontend reference, e.g. a second tab, discarding the wrong, newer chat).
    def conclude_concept_chat(
        self,
        *,
        reason: str,
        concept_id: Optional[str],
        idempotency_key: str,
        expected_chat_id: Optional[str] = None,
    ) -> Dict:
        return self._idempotent(
            "conclude_concept_chat",
            idempotency_key,
            lambda: self._conclude_concept_chat(reason, concept_id, idempotency_key, expected_chat_id),
        )

    def _conclude_concept_chat(
        self, reason: str, concept_id: Optional[str], idempotency_key: str, expected_chat_id: Optional[str] = None
    ) -> Dict:
        chat = self.store.one("SELECT * FROM concept_chats WHERE status = 'active'")
        if not chat:
            return {"chat": None}
        if expected_chat_id and chat["chat_id"] != expected_chat_id:
            raise AppError("A different concept chat is now active -- reload before discarding.")
        now = clock.now()
        payload = {
            "chat_id": chat["chat_id"],
            "reason": reason,
            "concept_id": concept_id if reason == "saved" else None,
            "concluded_at": now,
        }
        self.git_writer.write_event("concept_chat_concluded", payload, idempotency_key)
        with self.store.connect() as conn:
            conn.execute(
                "UPDATE concept_chats SET status = 'archived', concept_id = ?, updated_at = ? WHERE chat_id = ?",
                (payload["concept_id"], now, chat["chat_id"]),
            )
        self.runtime_log.info(
            "concept_chat.concluded", chat_id=chat["chat_id"], reason=reason, concept_id=payload["concept_id"]
        )
        return {"chat": {**chat, "status": "archived", "concept_id": payload["concept_id"], "updated_at": now}}

    # Lists persisted chats, newest first, with a short preview of the opening message.
    def list_concept_chats(self) -> Dict:
        rows = self.store.all(
            """
            SELECT c.*,
                   (SELECT content FROM concept_chat_messages m
                    WHERE m.chat_id = c.chat_id AND m.role = 'user'
                    ORDER BY m.created_at LIMIT 1) AS preview
            FROM concept_chats c
            ORDER BY c.updated_at DESC
            """
        )
        return {"chats": rows}

    # Loads one chat and its full message history.
    def get_concept_chat(self, chat_id: str) -> Dict:
        chat = self._concept_chat(chat_id)
        return {"chat": chat, "messages": self._concept_chat_messages(chat_id)}

    # Starts or resumes a background concept-chat job, then streams its persisted progress.
    def concept_chat_stream(
        self,
        *,
        chat_id: Optional[str] = None,
        message: str,
        idempotency_key: str,
        attachments: Optional[List[Dict]] = None,
        current_draft: Optional[Dict[str, str]] = None,
    ) -> Iterable[Dict]:
        response = self._idempotent(
            "concept_chat_stream",
            idempotency_key,
            lambda: {"job": self._create_concept_chat_job(chat_id, message, idempotency_key, attachments, current_draft)},
        )
        return self._follow_concept_chat_job(response["job"]["job_id"])

    # Persists a chat message and launches the model stream outside the request path. current_draft
    # (the live contents of the Manual tab's editable fields, if the user already has a draft open)
    # is an ephemeral per-request hint, not persisted state -- it's passed straight to the model so
    # a continued chat is grounded in the current, possibly hand-edited draft. chat_id=None means
    # "there's no active chat yet, start one" -- there's no separate "New Chat"
    # step; the singleton check in _create_concept_chat still applies if one somehow is active.
    def _create_concept_chat_job(
        self,
        chat_id: Optional[str],
        message: str,
        idempotency_key: str,
        attachments: Optional[List[Dict]] = None,
        current_draft: Optional[Dict[str, str]] = None,
    ) -> Dict:
        if chat_id is None:
            chat_id = self._create_concept_chat(None, idempotency_key)["chat"]["chat_id"]
        chat = self._concept_chat(chat_id)
        if chat["status"] != "active":
            raise AppError("Concept chat is not active")
        stored = self._store_attachments(attachments)
        user_message = self._record_concept_chat_message(
            chat_id=chat_id, role="user", content=message, provenance={}, attachments=stored
        )
        assistant_message = self._record_concept_chat_message(
            chat_id=chat_id, role="assistant", content="", provenance={"status": "running"}
        )
        now = clock.now()
        job = {
            "job_id": new_id(),
            "chat_id": chat_id,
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
                INSERT INTO concept_chat_jobs
                (job_id, chat_id, user_message_id, assistant_message_id, idempotency_key, status, error,
                 created_at, updated_at, completed_at)
                VALUES (?, ?, ?, ?, ?, 'running', NULL, ?, ?, NULL)
                """,
                (
                    job["job_id"],
                    chat_id,
                    user_message["message_id"],
                    assistant_message["message_id"],
                    idempotency_key,
                    now,
                    now,
                ),
            )
            conn.execute("UPDATE concept_chats SET updated_at = ? WHERE chat_id = ?", (now, chat_id))
        self.git_writer.write_event("concept_chat_message_recorded", {"messages": [user_message]}, idempotency_key)
        self._start_concept_chat_thread(job["job_id"], current_draft)
        return job

    # Starts one daemon worker per concept-chat job so request disconnects do not cancel generation.
    def _start_concept_chat_thread(self, job_id: str, current_draft: Optional[Dict[str, str]] = None) -> None:
        if job_id in self._concept_chat_threads and self._concept_chat_threads[job_id].is_alive():
            return
        thread = threading.Thread(target=self._run_concept_chat_job, args=(job_id, current_draft), daemon=True)
        self._concept_chat_threads[job_id] = thread
        thread.start()

    # Runs a tutor model stream for the chat and persists each visible delta into the assistant message.
    def _run_concept_chat_job(self, job_id: str, current_draft: Optional[Dict[str, str]] = None) -> None:
        job = self._concept_chat_job(job_id)
        messages = [
            message
            for message in self._concept_chat_messages(job["chat_id"])
            if message["message_id"] != job["assistant_message_id"]
        ]
        holistic_notes = self._recent_evaluator_notes_across_concepts()
        attachments = self._windowed_attachment_payloads(messages, job["user_message_id"], CONCEPT_CHAT_HISTORY_WINDOW)
        completed = None
        try:
            for event in self.concept_capture.stream_chat_reply(
                messages=messages,
                holistic_notes=holistic_notes,
                current_draft=current_draft,
                attachments=attachments,
                idempotency_key=job["idempotency_key"],
            ):
                if event["type"] == "text_delta":
                    self._append_concept_chat_delta(job, event["text"])
                elif event["type"] == "message_completed":
                    completed = event
            if completed:
                self._complete_concept_chat_job(job, completed)
        except Exception as exc:
            self._fail_concept_chat_job(job, exc)

    # Streams newly persisted assistant text until the background chat job finishes.
    def _follow_concept_chat_job(self, job_id: str) -> Iterable[Dict]:
        sent_length = 0
        yield {"type": "job_started", "job_id": job_id}
        while True:
            job = self._concept_chat_job(job_id)
            message = self._concept_chat_message(job["assistant_message_id"])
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
                }
                return
            if job["status"] == "failed":
                yield {"type": "error", "error": job["error"] or "Concept chat job failed", "job_id": job_id}
                return
            time.sleep(0.05)

    # Appends one streamed chunk to the persisted assistant message for live refocus.
    def _append_concept_chat_delta(self, job: Dict, text: str) -> None:
        with self.store.connect() as conn:
            conn.execute(
                "UPDATE concept_chat_messages SET content = content || ? WHERE message_id = ?",
                (text, job["assistant_message_id"]),
            )
            conn.execute(
                "UPDATE concept_chat_jobs SET updated_at = ? WHERE job_id = ?",
                (clock.now(), job["job_id"]),
            )

    # Marks a concept-chat job complete and records the durable assistant message event.
    def _complete_concept_chat_job(self, job: Dict, completed: Dict) -> None:
        now = clock.now()
        provenance = completed.get("provenance", {})
        with self.store.connect() as conn:
            conn.execute(
                "UPDATE concept_chat_messages SET content = ?, provenance_json = ? WHERE message_id = ?",
                (completed["text"], dumps(provenance), job["assistant_message_id"]),
            )
        assistant_message = self._concept_chat_message_response(self._concept_chat_message(job["assistant_message_id"]))
        self.git_writer.write_event(
            "concept_chat_message_recorded", {"messages": [assistant_message]}, job["idempotency_key"]
        )
        with self.store.connect() as conn:
            conn.execute(
                "UPDATE concept_chat_jobs SET status = 'completed', updated_at = ?, completed_at = ? WHERE job_id = ?",
                (now, now, job["job_id"]),
            )
            conn.execute("UPDATE concept_chats SET updated_at = ? WHERE chat_id = ?", (now, job["chat_id"]))
        self.runtime_log.info(
            "concept_chat.job.completed",
            chat_id=job["chat_id"],
            job_id=job["job_id"],
            assistant_message_id=job["assistant_message_id"],
            content_length=len(completed["text"]),
        )

    # Marks a concept-chat job failed while preserving the user message and empty assistant row.
    def _fail_concept_chat_job(self, job: Dict, exc: Exception) -> None:
        with self.store.connect() as conn:
            conn.execute(
                "UPDATE concept_chat_jobs SET status = 'failed', error = ?, updated_at = ? WHERE job_id = ?",
                (str(exc), clock.now(), job["job_id"]),
            )
        self.runtime_log.error("concept_chat.job.failed", exc, chat_id=job["chat_id"], job_id=job["job_id"])

    # Drafts a concept (title + markdown) from a chat's transcript and any discussed attachments.
    # Never auto-saved -- the caller reviews/edits before calling create_concept.
    def draft_concept_from_chat(self, chat_id: str, current_draft: Optional[Dict[str, str]] = None) -> Dict:
        self._concept_chat(chat_id)
        messages = self._concept_chat_messages(chat_id)
        if not messages:
            raise AppError("Chat has no messages to draft a concept from")
        attachments = [
            {"path": attachment["path"], "media_type": attachment["media_type"]}
            for message in messages
            for attachment in (message.get("attachments") or [])
        ]
        # Prefer the most recently discussed attachments, since those are most likely what the
        # draft should actually look at; fall back to none if the chat never had one.
        current_attachments: List[Dict] = []
        for message in reversed(messages):
            if message.get("attachments"):
                current_attachments = self._attachment_payloads_for_message_id(message["message_id"])
                break
        draft = self.concept_capture.draft_concept(
            messages=messages, current_draft=current_draft, attachments=current_attachments, idempotency_key=new_id()
        )
        return {"draft": draft, "attachments": attachments}

    # Starts a concept-editing chat for an existing concept, decoupled from the review session it
    # may have been opened from: seeded with a copy of a review presentation's tutor discussion (if
    # any) so the tutor doesn't start from zero, but nothing sent here is ever appended back to that
    # presentation's own history, and nothing here is visible from the review session again.
    def start_concept_edit_chat(
        self, *, concept_id: str, presentation_id: Optional[str] = None, idempotency_key: str
    ) -> Dict:
        return self._idempotent(
            "start_concept_edit_chat",
            idempotency_key,
            lambda: self._start_concept_edit_chat(concept_id, presentation_id, idempotency_key),
        )

    def _start_concept_edit_chat(
        self, concept_id: str, presentation_id: Optional[str], idempotency_key: str
    ) -> Dict:
        concept = self._concept(concept_id)
        chat = self._create_concept_chat(concept["deck_id"], idempotency_key, editing_concept_id=concept_id)["chat"]
        if presentation_id:
            seed_rows = self.store.all(
                "SELECT * FROM tutor_messages WHERE presentation_id = ? ORDER BY created_at",
                (presentation_id,),
            )
            for row in seed_rows:
                if not row["content"]:
                    continue  # skip an empty still-running/failed assistant placeholder
                self._record_concept_chat_message(
                    chat_id=chat["chat_id"],
                    role=row["role"],
                    content=row["content"],
                    provenance={"seeded_from_presentation_id": presentation_id},
                    attachments=self._attachments_for_message_id(row["message_id"]),
                )
        return {"chat": chat, "concept": concept}

    # Fetches a persisted concept chat or raises an application-level not-found error.
    def _concept_chat(self, chat_id: str) -> Dict:
        chat = self.store.one("SELECT * FROM concept_chats WHERE chat_id = ?", (chat_id,))
        if not chat:
            raise AppError("Concept chat not found")
        return chat

    # Fetches a background concept-chat job or raises an application-level not-found error.
    def _concept_chat_job(self, job_id: str) -> Dict:
        job = self.store.one("SELECT * FROM concept_chat_jobs WHERE job_id = ?", (job_id,))
        if not job:
            raise AppError("Concept chat job not found")
        return job

    def _concept_chat_messages(self, chat_id: str) -> List[Dict]:
        rows = self.store.all(
            "SELECT * FROM concept_chat_messages WHERE chat_id = ? ORDER BY created_at",
            (chat_id,),
        )
        return [self._concept_chat_message_response(row) for row in rows]

    def _concept_chat_message(self, message_id: str) -> Dict:
        message = self.store.one("SELECT * FROM concept_chat_messages WHERE message_id = ?", (message_id,))
        if not message:
            raise AppError("Concept chat message not found")
        return message

    def _concept_chat_message_response(self, message: Dict) -> Dict:
        return {
            **message,
            "provenance": loads(message.get("provenance_json"), {}),
            "attachments": self._attachments_for_message_id(message["message_id"]),
        }

    # Persists one concept-chat message row (plus zero or more attachments) and returns its API payload.
    def _record_concept_chat_message(
        self, *, chat_id: str, role: str, content: str, provenance: Dict, attachments: Optional[List[Dict]] = None
    ) -> Dict:
        attachments = attachments or []
        message = {
            "message_id": new_id(),
            "chat_id": chat_id,
            "role": role,
            "content": content,
            "created_at": clock.now(),
            "provenance": provenance,
            "attachments": attachments,
        }
        with self.store.connect() as conn:
            conn.execute(
                """
                INSERT INTO concept_chat_messages
                (message_id, chat_id, role, content, created_at, provenance_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    message["message_id"],
                    chat_id,
                    role,
                    content,
                    message["created_at"],
                    dumps(provenance),
                ),
            )
            self._insert_message_attachments(conn, message["message_id"], attachments)
        return message

    # Running cross-concept evaluator ledger: most recent diagnoses across every concept, for the
    # concept-capture chat's "holistic" view of past performance (there is only one user in V1, so
    # this needs no user-scoping).
    def _recent_evaluator_notes_across_concepts(self, limit: int = 10) -> List[Dict]:
        rows = self.store.all(
            """
            SELECT a.assessed_at, a.scheduling_signal_json, a.diagnosis_json, c.title AS concept_title
            FROM assessments a
            JOIN concepts c ON c.concept_id = a.concept_id
            ORDER BY a.assessed_at DESC
            LIMIT ?
            """,
            (limit,),
        )
        return [
            {
                "assessed_at": row["assessed_at"],
                "label": loads(row["scheduling_signal_json"])["label"],
                "diagnosis": loads(row["diagnosis_json"]),
                "concept_title": row["concept_title"],
            }
            for row in rows
        ]
