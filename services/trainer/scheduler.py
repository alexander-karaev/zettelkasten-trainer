import hashlib
import json
import math
from datetime import timezone
from importlib.metadata import version
from typing import Dict

from fsrs import Card, Rating, Scheduler as FSRSScheduler, State

from .config import scheduler_settings_from_env
from .contracts import SCHEDULE_DECISION_SCHEMA, validate_schedule_decision, validate_scheduling_signal
from .ids import new_id
from .timeutils import parse_utc, utc_now


class Scheduler:
    """Subject-matter-blind FSRS v5 adapter; the session queue owns retries."""

    def __init__(self):
        self.fsrs = FSRSScheduler(
            **scheduler_settings_from_env(), learning_steps=(), relearning_steps=()
        )
        self.configuration = {"package": "fsrs", "version": version("fsrs"), **self.fsrs.to_dict()}
        encoded = json.dumps(self.configuration, sort_keys=True, separators=(",", ":"))
        self.config_revision = "sha256:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def decide(self, *, assessment: Dict, previous_state: Dict, decision_id: str = None) -> Dict:
        signal = validate_scheduling_signal(assessment["scheduling_signal"])
        decided_at = _timestamp(assessment["assessed_at"])
        card = self._card(previous_state, decided_at)
        if card.last_review and decided_at < card.last_review:
            raise ValueError("Review timestamp precedes the previous review")
        card, _ = self.fsrs.review_card(card, Rating(signal["rating"]), review_datetime=decided_at)
        next_state = {
            **card.to_dict(),
            "scheduler": "py-fsrs",
            "scheduler_config": self.configuration,
            "last_rating": signal["rating"],
            "reps": previous_state.get("reps", 0) + 1,
            # Count every Again attempt, including cold starts and session retries.
            "lapses": previous_state.get("lapses", 0) + int(signal["rating"] == 1),
            "previous_due_at": previous_state.get("next_due_at"),
            "last_review": _iso(card.last_review),
            "due": _iso(card.due),
            "next_due_at": _iso(card.due),
        }
        return validate_schedule_decision({
            "schema": SCHEDULE_DECISION_SCHEMA,
            "decision_id": decision_id or new_id(),
            "assessment_id": assessment["assessment_id"],
            "concept_id": assessment["concept_id"],
            "scheduler": "py-fsrs",
            "scheduler_config_revision": self.config_revision,
            "previous_state": previous_state,
            "next_state": next_state,
            "next_due_at": next_state["next_due_at"],
            "decided_at": _iso(decided_at),
        })

    def _card(self, state, now):
        if not isinstance(state, dict):
            raise ValueError("Previous scheduler state must be an object")
        for field in ("reps", "lapses"):
            value = state.get(field, 0)
            if type(value) is not int or value < 0:
                raise ValueError(f"Invalid scheduler {field}")
        if not state or state.get("scheduler") == "stub-fsrs-compatible":
            # Stub stability was an arbitrary counter, not an FSRS memory estimate.
            # Card IDs are library-local; concept identity remains on the decision.
            return Card(card_id=0, due=now)
        try:
            if state["scheduler"] != "py-fsrs" or state["state"] != State.Review.value:
                raise ValueError("Unsupported scheduler state")
            for field in ("stability", "difficulty"):
                value = state[field]
                if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                    raise ValueError(f"Invalid scheduler {field}")
            if not 1 <= state["difficulty"] <= 10 or state["step"] is not None:
                raise ValueError("Invalid FSRS review state")
            due = _timestamp(state["due"])
            if due != _timestamp(state["next_due_at"]):
                raise ValueError("Scheduler due timestamps disagree")
            return Card(
                card_id=0, state=State.Review, stability=state["stability"],
                difficulty=state["difficulty"], due=due,
                last_review=_timestamp(state["last_review"]),
            )
        except (KeyError, TypeError) as exc:
            raise ValueError("Malformed previous scheduler state") from exc


def _timestamp(value):
    parsed = parse_utc(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("Scheduler timestamps must include a timezone")
    return parsed.astimezone(timezone.utc)


def _iso(value):
    return value.isoformat().replace("+00:00", "Z")


def is_due(schedule_state: Dict, now_iso: str = None) -> bool:
    if not schedule_state or not schedule_state.get("next_due_at"):
        return True
    now = _timestamp(now_iso) if now_iso else utc_now()
    return _timestamp(schedule_state["next_due_at"]) <= now
