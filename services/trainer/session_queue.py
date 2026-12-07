from copy import deepcopy
from typing import Iterable, List, Optional, Tuple

from .domain_types import PresentedQueueItem, QueueItem, QueueState, RetryQueueItem
from .timeutils import parse_utc, utc_now_iso


def new_queue_state(ordinary: Iterable[QueueItem], retries: Optional[Iterable[RetryQueueItem]] = None) -> QueueState:
    """Create a serializable review queue state from ordinary and retry items."""
    return {
        "ordinary": list(ordinary),
        "retries": list(retries or []),
        "current": None,
        "presented_count": 0,
        "reviewed_concept_ids": [],
        "resolved_question_ids": [],
    }


def current_item(state: QueueState) -> Optional[PresentedQueueItem]:
    """Return the currently presented item without changing queue state."""
    return state.get("current")


def advance_to_next(state: QueueState, now_iso: str = None) -> Tuple[Optional[PresentedQueueItem], QueueState]:
    """Choose the next eligible retry or ordinary item when no item is current."""
    now_iso = now_iso or utc_now_iso()
    state = deepcopy(state)
    if state.get("current"):
        raise ValueError("Cannot advance while a question is already current")
    retry_index = _eligible_retry_index(state, now_iso)
    if retry_index is not None:
        item = state["retries"].pop(retry_index)
        return _present(item, state, "retry")
    if state["ordinary"]:
        item = state["ordinary"].pop(0)
        return _present(item, state, "ordinary")
    if state["retries"]:
        item = state["retries"].pop(0)
        return _present(item, state, "retry")
    return None, state


def answer_current(state: QueueState, rating_label: str, now_iso: str = None) -> QueueState:
    """Resolve the current item, requeueing it only when the rating is Again."""
    now_iso = now_iso or utc_now_iso()
    state = deepcopy(state)
    current = state.get("current")
    if not current:
        raise ValueError("No active question is currently presented")
    concept_id = current["concept_id"]
    question_id = current["question_id"]
    if concept_id not in state["reviewed_concept_ids"]:
        state["reviewed_concept_ids"].append(concept_id)
    if rating_label == "Again":
        state["retries"].append(
            {
                "concept_id": concept_id,
                "question_id": question_id,
                "enqueued_at": now_iso,
                "presented_count_at_enqueue": state["presented_count"],
            }
        )
    else:
        state["resolved_question_ids"].append(question_id)
        state["retries"] = [
            item for item in state["retries"] if item["question_id"] != question_id
        ]
    state["current"] = None
    return state


def clear_current(state: QueueState) -> QueueState:
    """Clear the current cursor without marking the item resolved or retryable."""
    state = deepcopy(state)
    state["current"] = None
    return state


def rate_presented(state: QueueState, item: QueueItem, rating_label: str, now_iso: str = None) -> QueueState:
    """Apply a manual rating to any presented item, even when it is no longer current."""
    current = state.get("current")
    if current and current["concept_id"] == item["concept_id"] and current["question_id"] == item["question_id"]:
        return answer_current(state, rating_label, now_iso)
    now_iso = now_iso or utc_now_iso()
    state = deepcopy(state)
    concept_id = item["concept_id"]
    question_id = item["question_id"]
    if concept_id not in state["reviewed_concept_ids"]:
        state["reviewed_concept_ids"].append(concept_id)
    if rating_label == "Again":
        state["retries"].append(
            {
                "concept_id": concept_id,
                "question_id": question_id,
                "enqueued_at": now_iso,
                "presented_count_at_enqueue": state["presented_count"],
            }
        )
    elif question_id not in state["resolved_question_ids"]:
        state["resolved_question_ids"].append(question_id)
        state["retries"] = [retry for retry in state["retries"] if retry["question_id"] != question_id]
    return state


def unresolved_retries_from_state(state: QueueState) -> List[RetryQueueItem]:
    """Extract retry items that should survive when a stopped session resumes."""
    retries = list(state.get("retries", []))
    current = state.get("current")
    if current and current.get("source") == "retry":
        retries.append(
            {
                "concept_id": current["concept_id"],
                "question_id": current["question_id"],
                "enqueued_at": current.get("enqueued_at") or utc_now_iso(),
                "presented_count_at_enqueue": current.get("presented_count_at_enqueue") or state.get("presented_count", 0),
            }
        )
    return retries


def is_complete(state: QueueState) -> bool:
    """Return whether the queue has no current, ordinary, or retry work left."""
    return not state.get("current") and not state.get("ordinary") and not state.get("retries")


def _present(item: QueueItem, state: QueueState, source: str) -> Tuple[PresentedQueueItem, QueueState]:
    """Mark an item as currently presented and increment presentation count."""
    state["presented_count"] += 1
    presented: PresentedQueueItem = {**item, "source": source}
    state["current"] = presented
    return presented, state


def _eligible_retry_index(state: QueueState, now_iso: str) -> Optional[int]:
    """Find the first retry eligible by resume, presentation gap, or elapsed time."""
    now = parse_utc(now_iso)
    for index, item in enumerate(state["retries"]):
        if item.get("eligible_immediately"):
            return index
        if state["presented_count"] - int(item["presented_count_at_enqueue"]) >= 2:
            return index
        enqueued = parse_utc(item["enqueued_at"])
        if (now - enqueued).total_seconds() >= 120:
            return index
    return None
