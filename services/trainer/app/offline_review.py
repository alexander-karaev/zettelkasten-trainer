from typing import Dict, Optional, cast

from ..domain_types import QueueState, ReviewSessionRow
from ..ids import new_id
from ..session_queue import current_item
from ..storage import loads
from . import clock
from .common import AppError, _rating_for_label


class OfflineReviewMixin:
    """Offline review: snapshots of server sessions for the browser to review offline, and merging
    the ratings made offline back in by question."""

    # Everything a device needs to keep reviewing with no connection: for every
    # deck, its open session's remaining queue -- the current card, the queue, and anything it
    # would pick up on its next advance -- with full question content. A deck with cards due but no
    # open session gets one here: devices never create sessions themselves, so this is the only way
    # a deck becomes reviewable offline. Each item also carries how many reviews its question had
    # at this moment, which offline ratings are later checked against (see _rate_offline_question).
    def sync_offline_sessions(self) -> Dict:
        snapshots = []
        for deck in self.list_decks()["decks"]:
            session = self._active_session_row(deck["deck_id"])
            if not session and deck["due_count"] > 0:
                started = self.start_session(
                    deck_id=deck["deck_id"], idempotency_key=f"offline-sync:{deck['deck_id']}:{new_id()}"
                )["session"]
                session = self._active_session_row(deck["deck_id"]) if started["status"] == "active" else None
            snapshots.append(self._offline_session_snapshot(deck["deck_id"], session))
        return {"synced_at": clock.now(), "sessions": snapshots}

    def _offline_session_snapshot(self, deck_id: str, session: Optional[ReviewSessionRow]) -> Dict:
        if not session:
            return {"deck_id": deck_id, "session_id": None, "queue_state": None, "items": []}
        state = cast(QueueState, loads(session["queue_state_json"]))
        late_ordinary, late_retries = self._late_queue_items(session, state)
        state = {
            **state,
            "ordinary": list(state.get("ordinary", [])) + late_ordinary,
            "retries": list(state.get("retries", [])) + late_retries,
        }
        current = current_item(state)
        queued: Dict[str, str] = {}
        for item in ([current] if current else []) + state["ordinary"] + state["retries"]:
            queued.setdefault(item["question_id"], item["concept_id"])
        items = []
        for question_id, concept_id in queued.items():
            question = self._question(question_id)
            concept = self._concept(concept_id)
            items.append(
                {
                    "concept_id": concept["concept_id"],
                    "concept_title": concept["title"],
                    "question_id": question_id,
                    "user_question_markdown": question["user_question_markdown"],
                    "hidden_reference_answer": question["hidden_reference_answer"],
                    "prior_attempts": self._attempt_count(question_id),
                }
            )
        return {"deck_id": deck_id, "session_id": session["session_id"], "queue_state": state, "items": items}

    def _attempt_count(self, question_id: str) -> int:
        return self.store.one("SELECT COUNT(*) AS n FROM review_attempts WHERE question_id = ?", (question_id,))["n"]

    # Replays one rating made offline.
    def rate_offline_question(
        self,
        *,
        deck_id: str,
        question_id: str,
        label: str,
        idempotency_key: str,
        session_id: Optional[str] = None,
        based_on_attempts: Optional[int] = None,
    ) -> Dict:
        return self._idempotent(
            "rate_offline_question",
            idempotency_key,
            lambda: self._rate_offline_question(
                deck_id, question_id, label, idempotency_key, session_id, based_on_attempts
            ),
        )

    # Rates a specific question rather than "whatever the server has focused", so the order the
    # device and the server saw cards in no longer matters. The server wins every
    # conflict: if the question has had any review since the device's snapshot (based_on_attempts
    # -- from another device, or this one while online), the offline rating is dropped as
    # "superseded"; if it's no longer in the deck's open session at all (retired by an edit, no
    # longer due), it's dropped as "not_due". Either way nothing changes on the server.
    def _rate_offline_question(
        self,
        deck_id: str,
        question_id: str,
        label: str,
        idempotency_key: str,
        session_id: Optional[str],
        based_on_attempts: Optional[int],
    ) -> Dict:
        _rating_for_label(label)
        question = self.store.one("SELECT * FROM prepared_questions WHERE question_id = ?", (question_id,))
        if not question:
            raise AppError("Question not found")
        if based_on_attempts is not None and self._attempt_count(question_id) > based_on_attempts:
            return {"outcome": "superseded"}
        concept = self._concept(question["concept_id"])
        session = (
            self.store.one("SELECT * FROM review_sessions WHERE session_id = ?", (session_id,)) if session_id else None
        )
        if not session or session["status"] != "active" or session["deck_id"] != concept["deck_id"]:
            # The snapshot's session ended meanwhile (e.g. Finish Session on another device). The
            # card is still due if nobody reviewed it, so it belongs in the deck's next session.
            if not self._active_session_row(concept["deck_id"]):
                self.start_session(deck_id=concept["deck_id"], idempotency_key=f"{idempotency_key}:start")
            session = self._active_session_row(concept["deck_id"])
        if not session:
            return {"outcome": "not_due"}
        presentation = self._open_presentation_for_question(session, question)
        if not presentation:
            return {"outcome": "not_due"}
        target_session_id = session["session_id"]
        if self._session(target_session_id)["focused_presentation_id"] != presentation["presentation_id"]:
            self._focus_presentation(target_session_id, presentation["presentation_id"], f"{idempotency_key}:focus")
        self._rate_focused_presentation(
            target_session_id, label, idempotency_key, expected_presentation_id=presentation["presentation_id"]
        )
        self._refocus_current(target_session_id, idempotency_key)
        return {"outcome": "applied", "session": self._session_response(target_session_id)["session"]}
