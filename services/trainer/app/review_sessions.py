from typing import Dict, List, Optional, Tuple, cast

from ..contracts import RATING_LABELS
from ..domain_types import QueueItem, QueueState, ReviewSession, ReviewSessionRow, RetryQueueItem
from ..ids import new_id
from ..scheduler import is_due
from ..session_queue import (
    advance_to_next,
    answer_current,
    clear_current,
    current_item,
    new_queue_state,
    rate_presented,
    unresolved_retries_from_state,
)
from ..storage import dumps, loads
from . import clock
from .common import (
    AppError,
    _TUTOR_EVALUATION_PENDING_PREDICATE,
    _CHAT_GRADING_PENDING_PREDICATE,
    _CONCEPTS_AWAITING_GRADING_SQL,
    _rating_for_label,
)


class ReviewSessionsMixin:
    """Review sessions: building the due queue, presenting questions, showing answers, manual ratings
    and typed attempts, and ending a session once its queue runs out."""

    # Starts or resumes the active deck session once per idempotency key.
    def start_session(self, *, deck_id: str, idempotency_key: str) -> Dict:
        return self._idempotent("start_session", idempotency_key, lambda: self._start_session(deck_id, idempotency_key))

    # Collects the due ordinary items and durable Again retries for a deck, exactly as a fresh
    # session would queue them -- shared by _start_session (which persists a session from this) and
    # _due_count (a pure read of how many that would be).
    def _due_queue_items(self, deck_id: str) -> Tuple[List[QueueItem], List[RetryQueueItem]]:
        now = clock.now()
        retry_questions = self.store.all(
            """
            SELECT q.question_id, q.concept_id, q.retry_enqueued_at
            FROM prepared_questions q
            JOIN concepts c ON c.concept_id = q.concept_id
            WHERE c.deck_id = ? AND q.state = 'active' AND q.retry_enqueued_at IS NOT NULL
            ORDER BY q.retry_enqueued_at, c.created_at
            """,
            (deck_id,),
        )
        retries = [
            {
                "question_id": item["question_id"],
                "concept_id": item["concept_id"],
                "enqueued_at": item["retry_enqueued_at"],
                "presented_count_at_enqueue": 0,
                "eligible_immediately": True,
            }
            for item in retry_questions
        ]
        ordinary = cast(
            List[QueueItem],
            self.store.all(
                """
                SELECT q.question_id, q.concept_id
                FROM prepared_questions q
                JOIN concepts c ON c.concept_id = q.concept_id
                WHERE c.deck_id = ? AND q.state = 'active' AND q.retry_enqueued_at IS NULL
                ORDER BY c.created_at
                """,
                (deck_id,),
            ),
        )
        ordinary = [item for item in ordinary if is_due(self._latest_schedule_state(item["concept_id"]), now)]
        awaiting = self._concepts_awaiting_grading()
        return (
            [item for item in ordinary if item["concept_id"] not in awaiting],
            [item for item in retries if item["concept_id"] not in awaiting],
        )

    def _concepts_awaiting_grading(self) -> set:
        return {row["concept_id"] for row in self.store.all(_CONCEPTS_AWAITING_GRADING_SQL)}

    # Builds a deck queue, prioritizing durable Again retries before ordinary active questions.
    def _start_session(self, deck_id: str, idempotency_key: str) -> Dict:
        self._deck(deck_id)
        existing = self.store.one(
            "SELECT * FROM review_sessions WHERE deck_id = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
            (deck_id,),
        )
        if existing:
            self.runtime_log.info(
                "review_session.reused_active",
                session_id=existing["session_id"],
                deck_id=deck_id,
            )
            resumed = self.get_next(existing["session_id"])
            if resumed["session"]["status"] == "active":
                return resumed
            # It had nothing left (e.g. left open from before sessions ended on their own) and was
            # just completed -- start a fresh one with whatever is due now.
        now = clock.now()
        ordinary, retries = self._due_queue_items(deck_id)
        state = new_queue_state(ordinary, retries)
        session: ReviewSession = {
            "session_id": new_id(),
            "deck_id": deck_id,
            "status": "active",
            "created_at": now,
            "updated_at": now,
            "focused_presentation_id": None,
            "queue_state": state,
        }
        with self.store.connect() as conn:
            conn.execute(
                """
                INSERT INTO review_sessions
                (session_id, deck_id, status, created_at, updated_at, focused_presentation_id, queue_state_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (session["session_id"], deck_id, "active", now, now, None, dumps(state)),
            )
        self.git_writer.write_event("review_session_started", {"session": session}, idempotency_key)
        self.runtime_log.info(
            "review_session.started",
            session_id=session["session_id"],
            deck_id=deck_id,
            ordinary_count=len(ordinary),
            retry_count=len(retries),
        )
        return self.get_next(session["session_id"])

    # Pure read: the same due ordinary + durable-retry items _start_session would queue for this
    # deck right now, with full question content -- including hidden_reference_answer, normally
    # gated behind answer_revealed_at (_presentation_response) but there's no round trip available
    # to gate on once a device has no server access. No session/presentation rows are created, no
    # event is written, no idempotency key -- this never mutates anything.
    def _active_session_row(self, deck_id: str) -> Optional[ReviewSessionRow]:
        return self.store.one(
            "SELECT * FROM review_sessions WHERE deck_id = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
            (deck_id,),
        )

    # The question's still-open presentation in this session, presenting it out of the queue first
    # if it hasn't been shown yet. Leaves the session's current card where it is. None if the
    # question isn't in this session at all.
    def _open_presentation_for_question(self, session: ReviewSessionRow, question: Dict) -> Optional[Dict]:
        session_id = session["session_id"]
        existing = self.store.one(
            """
            SELECT * FROM review_presentations
            WHERE session_id = ? AND question_id = ? AND status IN ('presented', 'answer_revealed')
            ORDER BY shown_at DESC, presentation_id DESC
            LIMIT 1
            """,
            (session_id, question["question_id"]),
        )
        if existing:
            return existing
        state = self._queue_new_active_questions(session, cast(QueueState, loads(session["queue_state_json"])))
        found = None
        for key, source in (("ordinary", "ordinary"), ("retries", "retry")):
            items = list(state.get(key, []))
            for index, item in enumerate(items):
                if item["question_id"] == question["question_id"]:
                    found = {"concept_id": item["concept_id"], "question_id": item["question_id"], "source": source}
                    del items[index]
                    state = {**state, key: items}
                    break
            if found:
                break
        if not found:
            return None
        state = {**state, "presented_count": state.get("presented_count", 0) + 1}
        now = clock.now()
        with self.store.connect() as conn:
            presentation = self._insert_presentation(conn, session_id, found, now)
            conn.execute(
                """
                UPDATE review_sessions SET queue_state_json = ?, updated_at = ?, focused_presentation_id = ?
                WHERE session_id = ?
                """,
                (dumps(state), now, presentation["presentation_id"], session_id),
            )
        self.git_writer.write_event("question_presented", {"presentation": presentation, "queue_state": state})
        return presentation

    # After rating a card out of order, put the session's focus back on its current card, so a
    # device reviewing it online keeps seeing the card it was on.
    def _refocus_current(self, session_id: str, idempotency_key: str) -> None:
        session = self._session(session_id)
        if session["status"] != "active":
            return
        state = cast(QueueState, loads(session["queue_state_json"]))
        current = self._current_presentation_for_item(session_id, current_item(state))
        if current and session["focused_presentation_id"] != current["presentation_id"]:
            self._focus_presentation(session_id, current["presentation_id"], f"{idempotency_key}:refocus")

    # Returns the current API shape for an existing review session.
    def get_session(self, session_id: str) -> Dict:
        return self._session_response(session_id)

    # Advances a session queue and returns the next active item.
    def get_next(self, session_id: str) -> Dict:
        return self._advance_session(session_id, clear_existing_current=False)

    # Opens the next queued question, optionally leaving the old presentation unresolved.
    def _advance_session(self, session_id: str, clear_existing_current: bool) -> Dict:
        session = self._session(session_id)
        if session["status"] != "active":
            return self._session_response(session_id)
        state = cast(QueueState, loads(session["queue_state_json"]))
        state = self._queue_new_active_questions(session, state)
        previous_current = current_item(state)
        if current_item(state):
            if not clear_existing_current:
                self.runtime_log.info(
                    "review_session.advance_kept_current",
                    session_id=session_id,
                    current_question_id=previous_current["question_id"],
                    current_concept_id=previous_current["concept_id"],
                )
                return self._session_response(session_id)
            # A tutor's live "Again" grade re-enqueues this item as a same-session retry, exactly
            # like a manual Again, via answer_current -- but with no scheduler call here: FSRS
            # scheduling for tutor-graded (never manually rated) concepts is deferred to the async
            # evaluator batch (see _create_evaluation_batch). If there is no live grade yet (the
            # user never chatted, or already manually rated it), fall back to today's behavior of
            # discarding the cursor with no retry bookkeeping.
            current_presentation = self._current_presentation_for_item(session_id, previous_current)
            live_grade = self._latest_tutor_grade(current_presentation["presentation_id"]) if current_presentation else None
            state = answer_current(state, live_grade["label"], clock.now()) if live_grade else clear_current(state)
        item, next_state = advance_to_next(state)
        presentation = None
        now = clock.now()
        with self.store.connect() as conn:
            if item:
                presentation = self._insert_presentation(conn, session_id, item, now)
            conn.execute(
                """
                UPDATE review_sessions
                SET queue_state_json = ?, updated_at = ?, focused_presentation_id = COALESCE(?, focused_presentation_id)
                WHERE session_id = ?
                """,
                (dumps(next_state), now, presentation["presentation_id"] if presentation else None, session_id),
            )
        if presentation:
            self.git_writer.write_event("question_presented", {"presentation": presentation, "queue_state": next_state})
        else:
            self._complete_session_if_exhausted(session_id)
        self.runtime_log.info(
            "review_session.advanced",
            session_id=session_id,
            cleared_previous_current=bool(previous_current and clear_existing_current),
            previous_question_id=previous_current["question_id"] if previous_current else None,
            next_question_id=item["question_id"] if item else None,
            next_concept_id=item["concept_id"] if item else None,
            presentation_id=presentation["presentation_id"] if presentation else None,
            ordinary_count=len(next_state.get("ordinary", [])),
            retry_count=len(next_state.get("retries", [])),
            has_current=bool(current_item(next_state)),
        )
        return self._session_response(session_id)

    # A session ends on its own once nothing is left to present. Ungraded tutor chats (or a tutor
    # reply still streaming) keep it open, so they can still be finished one by one via Finish
    # Concept or all at once via Finish Session.
    def _complete_session_if_exhausted(self, session_id: str) -> None:
        session = self._session(session_id)
        if session["status"] != "active":
            return
        state = cast(QueueState, loads(session["queue_state_json"]))
        if current_item(state) or state.get("ordinary") or state.get("retries"):
            return
        open_chat = self.store.one(
            f"SELECT 1 FROM review_presentations p WHERE {_TUTOR_EVALUATION_PENDING_PREDICATE} LIMIT 1",
            (session_id,),
        )
        running_tutor_job = self.store.one(
            "SELECT 1 FROM tutor_jobs WHERE session_id = ? AND status = 'running' LIMIT 1", (session_id,)
        )
        if open_chat or running_tutor_job:
            return
        self._finish_session(session_id, f"auto-finish:{session_id}")

    # Adds active questions that were generated after this active session was opened.
    def _queue_new_active_questions(self, session: ReviewSessionRow, state: QueueState) -> QueueState:
        new_ordinary, new_retries = self._late_queue_items(session, state)
        if not new_ordinary and not new_retries:
            return state
        self.runtime_log.info(
            "review_session.late_questions_queued",
            session_id=session["session_id"],
            deck_id=session["deck_id"],
            ordinary_added=len(new_ordinary),
            retries_added=len(new_retries),
        )
        return {
            **state,
            "ordinary": list(state.get("ordinary", [])) + new_ordinary,
            "retries": list(state.get("retries", [])) + new_retries,
        }

    # Questions that became due, or were generated, after the session's queue was built and that
    # it doesn't hold yet -- what _queue_new_active_questions appends. Read-only, so the deck list's
    # due count can use it too.
    def _late_queue_items(
        self, session: ReviewSessionRow, state: QueueState
    ) -> Tuple[List[QueueItem], List[RetryQueueItem]]:
        known_question_ids = set(state.get("resolved_question_ids", []))
        current = current_item(state)
        if current:
            known_question_ids.add(current["question_id"])
        known_question_ids.update(item["question_id"] for item in state.get("ordinary", []))
        known_question_ids.update(item["question_id"] for item in state.get("retries", []))
        known_question_ids.update(
            row["question_id"]
            for row in self.store.all(
                "SELECT question_id FROM review_presentations WHERE session_id = ?",
                (session["session_id"],),
            )
        )
        rows = self.store.all(
            """
            SELECT q.question_id, q.concept_id, q.retry_enqueued_at, c.created_at
            FROM prepared_questions q
            JOIN concepts c ON c.concept_id = q.concept_id
            WHERE c.deck_id = ? AND q.state = 'active'
            ORDER BY c.created_at, q.created_at
            """,
            (session["deck_id"],),
        )
        new_ordinary = []
        new_retries = []
        now = clock.now()
        awaiting = self._concepts_awaiting_grading()
        for row in rows:
            if row["question_id"] in known_question_ids or row["concept_id"] in awaiting:
                continue
            if row.get("retry_enqueued_at"):
                new_retries.append(
                    {
                        "concept_id": row["concept_id"],
                        "question_id": row["question_id"],
                        "enqueued_at": row["retry_enqueued_at"],
                        "presented_count_at_enqueue": state.get("presented_count", 0),
                        "eligible_immediately": True,
                    }
                )
            elif is_due(self._latest_schedule_state(row["concept_id"]), now):
                new_ordinary.append({"concept_id": row["concept_id"], "question_id": row["question_id"]})
        return new_ordinary, new_retries

    # How many cards pressing Review on this deck would put in front of the user right now: what's
    # left in its active session (the unfinished current card, its queue, and anything it would pick
    # up on the next advance), or, with no session open, what a new one would start with.
    def _due_count(self, deck_id: str) -> int:
        session = self._active_session_row(deck_id)
        if not session:
            ordinary, retries = self._due_queue_items(deck_id)
            return len(ordinary) + len(retries)
        state = cast(QueueState, loads(session["queue_state_json"]))
        late_ordinary, late_retries = self._late_queue_items(cast(ReviewSessionRow, session), state)
        return (
            (1 if current_item(state) else 0)
            + len(state.get("ordinary", []))
            + len(state.get("retries", []))
            + len(late_ordinary)
            + len(late_retries)
        )

    # Advances a session queue once for a client-provided idempotency key.
    def advance_session(self, *, session_id: str, idempotency_key: str) -> Dict:
        return self._idempotent(
            "advance_session",
            idempotency_key,
            lambda: self._advance_session(session_id, clear_existing_current=True),
        )

    # Records that the focused question's answer was revealed to the user.
    def show_answer(self, *, session_id: str, idempotency_key: str) -> Dict:
        return self._idempotent("show_answer", idempotency_key, lambda: self._show_answer(session_id, idempotency_key))

    # Marks the focused presentation with a manual Anki-style rating.
    def rate_focused_presentation(
        self, *, session_id: str, label: str, idempotency_key: str, presentation_id: Optional[str] = None
    ) -> Dict:
        return self._idempotent(
            "rate_focused_presentation",
            idempotency_key,
            lambda: self._rate_focused_presentation(session_id, label, idempotency_key, presentation_id),
        )

    # Switches the visible question/chat without changing queue order.
    def focus_presentation(self, *, session_id: str, presentation_id: str, idempotency_key: str) -> Dict:
        return self._idempotent(
            "focus_presentation",
            idempotency_key,
            lambda: self._focus_presentation(session_id, presentation_id, idempotency_key),
        )

    # Marks the focused presentation as answer-revealed and returns its reference answer.
    def _show_answer(self, session_id: str, idempotency_key: str) -> Dict:
        if self._session(session_id)["status"] != "active":
            raise AppError("Session is not active")
        presentation = self._focused_presentation(session_id)
        now = clock.now()
        with self.store.connect() as conn:
            updated = conn.execute(
                """
                UPDATE review_presentations
                SET status = CASE WHEN status = 'presented' THEN 'answer_revealed' ELSE status END,
                    answer_revealed_at = COALESCE(answer_revealed_at, ?)
                WHERE presentation_id = ?
                """,
                (now, presentation["presentation_id"]),
            )
        self.git_writer.write_event(
            "answer_revealed",
            {"presentation_id": presentation["presentation_id"], "revealed_at": now},
            idempotency_key,
        )
        self.runtime_log.info(
            "review_presentation.answer_revealed",
            session_id=session_id,
            presentation_id=presentation["presentation_id"],
            concept_id=presentation["concept_id"],
            question_id=presentation["question_id"],
            old_status=presentation["status"],
            rows_updated=updated.rowcount,
        )
        return self._session_response(session_id)

    # Applies a manual label immediately to the scheduler and opens the next queued question.
    def _rate_focused_presentation(
        self, session_id: str, label: str, idempotency_key: str, expected_presentation_id: Optional[str] = None
    ) -> Dict:
        if self._session(session_id)["status"] != "active":
            raise AppError("Session is not active")
        rating = _rating_for_label(label)
        normalized_label = RATING_LABELS[rating]
        presentation = self._focused_presentation(session_id, expected_presentation_id=expected_presentation_id)
        if presentation["status"] == "manual_rated":
            raise AppError("Focused question was already rated")
        concept = self._concept(presentation["concept_id"])
        question = self._question(presentation["question_id"])
        session = self._session(session_id)
        state = cast(QueueState, loads(session["queue_state_json"]))
        now = clock.now()
        attempt = {
            "attempt_id": new_id(),
            "presentation_id": presentation["presentation_id"],
            "session_id": session_id,
            "concept_id": presentation["concept_id"],
            "question_id": presentation["question_id"],
            "idempotency_key": idempotency_key,
            "attempt_number": self._next_attempt_number(presentation["question_id"]),
            "answer_markdown": f"Manual rating: {normalized_label}",
            "submitted_at": now,
            "status": "assessed",
        }
        assessment = self._manual_assessment(attempt, normalized_label, rating, now)
        previous_state = self._latest_schedule_state(concept["concept_id"])
        decision = self.scheduler.decide(assessment=assessment, previous_state=previous_state)
        next_state = rate_presented(
            state,
            {"concept_id": presentation["concept_id"], "question_id": presentation["question_id"]},
            normalized_label,
            now,
        )
        next_presentation = None
        if not current_item(next_state):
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
            presentation_update = conn.execute(
                """
                UPDATE review_presentations
                SET status = 'manual_rated', closed_at = ?
                WHERE presentation_id = ? AND status != 'manual_rated'
                """,
                (now, presentation["presentation_id"]),
            )
            if presentation_update.rowcount == 0:
                raise AppError("Focused question was already rated")
            self._insert_attempt(conn, attempt)
            self._insert_assessment(conn, assessment)
            self._insert_decision(conn, decision)
            if next_presentation:
                self._insert_existing_presentation(conn, next_presentation)
            retry_clear = None
            generation_batch = None
            if normalized_label != "Again":
                retry_clear = conn.execute(
                    "UPDATE prepared_questions SET retry_enqueued_at = NULL WHERE question_id = ?",
                    (presentation["question_id"],),
                )
                generation_batch = self._queue_immediate_regeneration(conn, now, presentation["concept_id"])
            session_update = conn.execute(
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
            "manual_rating_submitted",
            {
                "attempt": attempt,
                "assessment": assessment,
                "decision": decision,
                "presentation": {**presentation, "status": "manual_rated", "closed_at": now},
                "next_presentation": next_presentation,
                "queue_state": next_state,
                # Durable audit trail for the override: what the tutor chat said at the moment the
                # manual label superseded it. Purely additive -- the messages are already stored
                # independently in tutor_messages, so nothing here changes projection behavior.
                "tutor_messages": self._tutor_messages(
                    session_id, presentation["question_id"], presentation["presentation_id"]
                ),
            },
            idempotency_key,
        )
        if generation_batch:
            self.git_writer.write_event(
                "generation_batch_created",
                {"batch": generation_batch, "concept_ids": [presentation["concept_id"]]},
                idempotency_key,
            )
        self.runtime_log.info(
            "review_presentation.manual_rated",
            session_id=session_id,
            presentation_id=presentation["presentation_id"],
            concept_id=presentation["concept_id"],
            question_id=presentation["question_id"],
            attempt_id=attempt["attempt_id"],
            assessment_id=assessment["assessment_id"],
            decision_id=decision["decision_id"],
            label=normalized_label,
            rating=rating,
            presentation_rows_updated=presentation_update.rowcount,
            retry_rows_cleared=retry_clear.rowcount if retry_clear else 0,
            session_rows_updated=session_update.rowcount,
            next_presentation_id=next_presentation["presentation_id"] if next_presentation else None,
            has_current=bool(current_item(next_state)),
        )
        # Rating the last queued card picks up any late-generated question, or ends the session.
        session_response = (
            self._session_response(session_id)
            if current_item(next_state)
            else self._advance_session(session_id, clear_existing_current=False)
        )
        return {
            "attempt": attempt,
            "assessment": assessment,
            "schedule_decision": decision,
            "session": session_response["session"],
        }

    # Changes which existing presentation the frontend is focused on.
    def _focus_presentation(self, session_id: str, presentation_id: str, idempotency_key: str) -> Dict:
        presentation = self._presentation(presentation_id)
        if presentation["session_id"] != session_id:
            raise AppError("Presentation does not belong to this session")
        now = clock.now()
        with self.store.connect() as conn:
            updated = conn.execute(
                "UPDATE review_sessions SET focused_presentation_id = ?, updated_at = ? WHERE session_id = ?",
                (presentation_id, now, session_id),
            )
        self.git_writer.write_event(
            "presentation_focused",
            {"session_id": session_id, "presentation_id": presentation_id, "focused_at": now},
            idempotency_key,
        )
        self.runtime_log.info(
            "review_presentation.focused",
            session_id=session_id,
            presentation_id=presentation_id,
            concept_id=presentation["concept_id"],
            question_id=presentation["question_id"],
            rows_updated=updated.rowcount,
        )
        return self._session_response(session_id)

    # Submits one answer for assessment and scheduling once per idempotency key.
    def submit_attempt(
        self,
        *,
        session_id: str,
        concept_id: str,
        question_id: str,
        answer_markdown: str,
        idempotency_key: str,
    ) -> Dict:
        return self._idempotent(
            "submit_attempt",
            idempotency_key,
            lambda: self._submit_attempt(session_id, concept_id, question_id, answer_markdown, idempotency_key),
        )

    # Records an attempt, evaluates it, schedules it, and updates queue state.
    def _submit_attempt(self, session_id: str, concept_id: str, question_id: str, answer_markdown: str, idempotency_key: str) -> Dict:
        session = self._session(session_id)
        if session["status"] != "active":
            raise AppError("Session is not active")
        state = cast(QueueState, loads(session["queue_state_json"]))
        current = current_item(state)
        if not current:
            raise AppError("No question is available for this session")
        if current["concept_id"] != concept_id or current["question_id"] != question_id:
            raise AppError("Submitted answer does not match the active question")
        concept = self._concept(concept_id)
        question = self._question(question_id)
        now = clock.now()
        attempt = self._attempt_by_idempotency_key(idempotency_key)
        if attempt:
            self._validate_retry_attempt(attempt, session_id, concept_id, question_id, answer_markdown)
            with self.store.connect() as conn:
                pending_update = conn.execute(
                    "UPDATE review_attempts SET status = 'pending' WHERE attempt_id = ?",
                    (attempt["attempt_id"],),
                )
            attempt["status"] = "pending"
            self.runtime_log.info(
                "review_attempt.retry_started",
                session_id=session_id,
                concept_id=concept_id,
                question_id=question_id,
                attempt_id=attempt["attempt_id"],
                rows_updated=pending_update.rowcount,
            )
        else:
            attempt_number = self._next_attempt_number(question_id)
            attempt = {
                "attempt_id": new_id(),
                "session_id": session_id,
                "concept_id": concept_id,
                "question_id": question_id,
                "idempotency_key": idempotency_key,
                "attempt_number": attempt_number,
                "answer_markdown": answer_markdown,
                "submitted_at": now,
                "status": "pending",
            }
            with self.store.connect() as conn:
                self._insert_attempt(conn, attempt)
            self.git_writer.write_event("review_attempt_submitted", {"attempt": attempt}, idempotency_key)
            self.runtime_log.info(
                "review_attempt.created",
                session_id=session_id,
                concept_id=concept_id,
                question_id=question_id,
                attempt_id=attempt["attempt_id"],
                attempt_number=attempt_number,
                answer_length=len(answer_markdown),
                status=attempt["status"],
            )
        try:
            self.runtime_log.info(
                "review_attempt.assessment_started",
                session_id=session_id,
                concept_id=concept_id,
                question_id=question_id,
                attempt_id=attempt["attempt_id"],
            )
            tutor_messages = self._tutor_messages(session_id, question_id)
            assessment = self.evaluator.assess(
                attempt=attempt,
                concept=concept,
                question=question,
                tutor_messages=tutor_messages,
                prior_attempts=self._attempts_for_question(question_id),
                last_presentation_answer_markdown=answer_markdown,
                attachments=self._evaluator_attachments(tutor_messages),
                idempotency_key=f"{idempotency_key}:assessment",
            )
            if assessment.get("verdict") == "ungraded":
                # This single-shot path has no "leave it as it was" handling (unlike the chat-based
                # finish-presentation flow) -- ask the caller to try again with a real answer rather
                # than silently crashing on a missing scheduling_signal below.
                raise AppError("Answer was too incomplete to grade -- please provide a fuller answer.")
            previous_state = self._latest_schedule_state(concept_id)
            decision = self.scheduler.decide(assessment=assessment, previous_state=previous_state)
            label = assessment["scheduling_signal"]["label"]
            next_state = answer_current(state, label)
            self.runtime_log.info(
                "review_attempt.assessment_succeeded",
                session_id=session_id,
                concept_id=concept_id,
                question_id=question_id,
                attempt_id=attempt["attempt_id"],
                assessment_id=assessment["assessment_id"],
                decision_id=decision["decision_id"],
                label=label,
                rating=assessment["scheduling_signal"]["rating"],
                next_due_at=decision["next_state"]["next_due_at"],
            )
        except Exception as exc:
            self._mark_attempt_assessment_failed(attempt, idempotency_key, exc)
            raise
        with self.store.connect() as conn:
            self._insert_assessment(conn, assessment)
            self._insert_decision(conn, decision)
            attempt_update = conn.execute(
                "UPDATE review_attempts SET status = 'assessed' WHERE attempt_id = ?",
                (attempt["attempt_id"],),
            )
            retry_clear = None
            generation_batch = None
            if label != "Again":
                retry_clear = conn.execute(
                    "UPDATE prepared_questions SET retry_enqueued_at = NULL WHERE question_id = ?",
                    (question_id,),
                )
                generation_batch = self._queue_immediate_regeneration(conn, clock.now(), concept_id)
            session_update = conn.execute(
                """
                UPDATE review_sessions
                SET queue_state_json = ?, updated_at = ?, focused_presentation_id = NULL
                WHERE session_id = ?
                """,
                (dumps(next_state), clock.now(), session_id),
            )
        self.git_writer.write_event("assessment_recorded", {"assessment": assessment}, idempotency_key)
        self.git_writer.write_event("schedule_decided", {"decision": decision}, idempotency_key)
        if generation_batch:
            self.git_writer.write_event(
                "generation_batch_created", {"batch": generation_batch, "concept_ids": [concept_id]}, idempotency_key
            )
        attempt["status"] = "assessed"
        self.runtime_log.info(
            "review_attempt.assessed",
            session_id=session_id,
            concept_id=concept_id,
            question_id=question_id,
            attempt_id=attempt["attempt_id"],
            assessment_id=assessment["assessment_id"],
            decision_id=decision["decision_id"],
            label=label,
            attempt_rows_updated=attempt_update.rowcount,
            retry_rows_cleared=retry_clear.rowcount if retry_clear else 0,
            session_rows_updated=session_update.rowcount,
            has_current=bool(current_item(next_state)),
            ordinary_count=len(next_state.get("ordinary", [])),
            retry_count=len(next_state.get("retries", [])),
        )
        return {
            "attempt": attempt,
            "assessment": assessment,
            "schedule_decision": decision,
            "session": self._session_response(session_id)["session"],
        }

    # Formats stored session state for API responses.
    def _session_response(self, session_id: str) -> Dict:
        session = self._session(session_id)
        state = cast(QueueState, loads(session["queue_state_json"]))
        focused = self._focused_presentation(session_id, required=False)
        presentations = [self._presentation_response(row) for row in self._presentations(session_id)]
        current = state.get("current")
        if current and not focused:
            raise AppError("Session current question is missing its focused presentation")
        active_item = None
        if focused:
            active_item = self._presentation_response(focused)
        return {
            "session": {
                **session,
                "queue_state": state,
                "active_item": active_item,
                "presentations": presentations,
                "queue_counts": {
                    "ordinary": len(state.get("ordinary", [])),
                    "retries": len(state.get("retries", [])),
                    "has_current": bool(current),
                },
                "grading": self._session_grading(session_id),
            }
        }

    # How a finished session's background grading stands, counted in concepts: still
    # waiting, graded, or judged too thin to grade (those are due again). Only attempts made by the
    # background grader count, not Finish Concept clicks made while the session was open.
    def _session_grading(self, session_id: str) -> Dict[str, int]:
        pending = self.store.one(
            f"""
            SELECT COUNT(DISTINCT p.concept_id) AS n FROM review_presentations p
            JOIN review_sessions s ON s.session_id = p.session_id
            WHERE p.session_id = ? AND s.status = 'completed' AND {_CHAT_GRADING_PENDING_PREDICATE}
            """,
            (session_id,),
        )["n"]
        row = self.store.one(
            """
            SELECT
                COUNT(DISTINCT CASE WHEN asm.attempt_id IS NOT NULL THEN a.concept_id END) AS graded,
                COUNT(DISTINCT CASE WHEN asm.attempt_id IS NULL THEN a.concept_id END) AS ungraded
            FROM review_attempts a
            LEFT JOIN assessments asm ON asm.attempt_id = a.attempt_id
            WHERE a.session_id = ? AND a.status = 'assessed' AND a.idempotency_key LIKE ?
            """,
            (session_id, f"grade-{session_id}:%"),
        )
        return {"pending": pending, "graded": row["graded"], "ungraded": row["ungraded"]}

    # Fetches a review session or raises an application-level not-found error.
    def _session(self, session_id: str) -> ReviewSessionRow:
        session = self.store.one("SELECT * FROM review_sessions WHERE session_id = ?", (session_id,))
        if not session:
            raise AppError("Session not found")
        return cast(ReviewSessionRow, session)

    # Fetches a presentation or raises an application-level not-found error.
    def _presentation(self, presentation_id: str) -> Dict:
        presentation = self.store.one("SELECT * FROM review_presentations WHERE presentation_id = ?", (presentation_id,))
        if not presentation:
            raise AppError("Presentation not found")
        return presentation

    # Fetches the session's focused presentation, optionally rejecting a stale client's expectation.
    def _focused_presentation(
        self, session_id: str, required: bool = True, expected_presentation_id: Optional[str] = None
    ) -> Dict:
        session = self._session(session_id)
        presentation_id = session.get("focused_presentation_id")
        if not presentation_id:
            if required:
                raise AppError("No focused question for this session")
            return None
        presentation = self._presentation(presentation_id)
        if presentation["session_id"] != session_id:
            if required:
                raise AppError("Focused question does not belong to this session")
            return None
        if expected_presentation_id is not None and presentation_id != expected_presentation_id:
            raise AppError("The focused question changed in another tab; refresh to continue.")
        return presentation

    # Finds the still-open presentation row backing a queue's current (concept_id, question_id)
    # item. Deliberately independent of focused_presentation_id, which tracks what the user is
    # viewing and can diverge from what the queue considers current (e.g. after focus_presentation).
    def _current_presentation_for_item(self, session_id: str, item: Optional[Dict]) -> Optional[Dict]:
        if not item:
            return None
        return self.store.one(
            """
            SELECT * FROM review_presentations
            WHERE session_id = ? AND concept_id = ? AND question_id = ?
              AND status IN ('presented', 'answer_revealed')
            ORDER BY shown_at DESC, presentation_id DESC
            LIMIT 1
            """,
            (session_id, item["concept_id"], item["question_id"]),
        )

    # Lists all presentations opened during a session in display order.
    def _presentations(self, session_id: str) -> List[Dict]:
        return self.store.all(
            "SELECT * FROM review_presentations WHERE session_id = ? ORDER BY shown_at, presentation_id",
            (session_id,),
        )

    # Formats a presentation as the frontend's focused review/chat item.
    def _presentation_response(self, presentation: Dict) -> Dict:
        question = self._question(presentation["question_id"])
        concept = self._concept(presentation["concept_id"])
        messages = self._tutor_messages(presentation["session_id"], question["question_id"], presentation["presentation_id"])
        latest_job = self._latest_tutor_job(presentation["presentation_id"])
        tutor_state = latest_job["status"] if latest_job else "idle"
        if not latest_job and any(message["role"] == "assistant" and message["content"] for message in messages):
            tutor_state = "completed"
        response = {
            "presentation_id": presentation["presentation_id"],
            "concept_id": concept["concept_id"],
            "concept_title": concept["title"],
            "roam_node_id": concept.get("roam_node_id"),
            "question_id": question["question_id"],
            "user_question_markdown": question["user_question_markdown"],
            "source": presentation["source"],
            "status": presentation["status"],
            "answer_revealed": bool(presentation.get("answer_revealed_at")),
            "messages": messages,
            "tutor_job": latest_job,
            "tutor_state": tutor_state,
            "live_grade": self._latest_tutor_grade(presentation["presentation_id"]),
        }
        if presentation.get("answer_revealed_at"):
            response["hidden_reference_answer"] = question["hidden_reference_answer"]
        return response

    # Computes the next per-question attempt number.
    def _next_attempt_number(self, question_id: str) -> int:
        row = self.store.one(
            "SELECT COUNT(*) AS attempt_count FROM review_attempts WHERE question_id = ?",
            (question_id,),
        )
        return int(row["attempt_count"]) + 1

    # Loads previous attempts for one question in scheduler order.
    def _attempts_for_question(self, question_id: str) -> List[Dict]:
        return self.store.all("SELECT * FROM review_attempts WHERE question_id = ? ORDER BY attempt_number", (question_id,))

    # Loads an existing attempt by mutation key so failed assessment work can be retried.
    def _attempt_by_idempotency_key(self, idempotency_key: str) -> Dict:
        return self.store.one("SELECT * FROM review_attempts WHERE idempotency_key = ?", (idempotency_key,))

    # Ensures an idempotency-key retry still refers to the same logical answer.
    def _validate_retry_attempt(
        self,
        attempt: Dict,
        session_id: str,
        concept_id: str,
        question_id: str,
        answer_markdown: str,
    ) -> None:
        if attempt["status"] == "assessed":
            raise AppError("Attempt has already been assessed")
        if (
            attempt["session_id"] != session_id
            or attempt["concept_id"] != concept_id
            or attempt["question_id"] != question_id
            or attempt["answer_markdown"] != answer_markdown
        ):
            raise AppError("Idempotency key was already used for a different attempt")

    # Inserts a new presentation opened from the queue cursor.
    def _insert_presentation(self, conn, session_id: str, item: Dict, now: str) -> Dict:
        presentation = {
            "presentation_id": new_id(),
            "session_id": session_id,
            "concept_id": item["concept_id"],
            "question_id": item["question_id"],
            "source": item["source"],
            "status": "presented",
            "shown_at": now,
            "answer_revealed_at": None,
            "closed_at": None,
        }
        self._insert_existing_presentation(conn, presentation)
        return presentation

    # Inserts a presentation payload that was already assigned a stable ID.
    def _insert_existing_presentation(self, conn, presentation: Dict) -> None:
        conn.execute(
            """
            INSERT INTO review_presentations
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

    # Inserts a review attempt row for evaluator or manual-rating flows.
    def _insert_attempt(self, conn, attempt: Dict) -> None:
        conn.execute(
            """
            INSERT INTO review_attempts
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
                attempt.get("idempotency_key"),
                attempt["attempt_number"],
                attempt["answer_markdown"],
                attempt["submitted_at"],
                attempt["status"],
            ),
        )

    # Marks unresolved retries from a stopped session so the next session can load them from DB state.
    def _mark_unresolved_retries(self, conn, state: QueueState, now: str) -> None:
        marked = 0
        for retry in unresolved_retries_from_state(state):
            updated = conn.execute(
                """
                UPDATE prepared_questions
                SET retry_enqueued_at = COALESCE(retry_enqueued_at, ?)
                WHERE question_id = ? AND state = 'active'
                """,
                (retry.get("enqueued_at") or now, retry["question_id"]),
            )
            marked += updated.rowcount
        self.runtime_log.info("review_session.unresolved_retries_marked", retry_count=marked)
