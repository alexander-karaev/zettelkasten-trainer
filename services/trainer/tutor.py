import re
from typing import Dict, Iterable, List, Optional

from .contracts import RATING_LABELS
from .model_gateway import ModelGateway

# The tutor is instructed (see GRADE_INSTRUCTION) to prefix every reply with this line so a live
# grade -- and a short rationale for it -- can ride inside the single streamed chat call instead
# of a second structured model call.
_GRADE_PREFIX_RE = re.compile(r"^GRADE:\s*(Again|Hard|Good|Easy)(?:\s*\|\s*([^\n]*))?\s*\n+")
_GRADE_PREFIX_MAX_BUFFER = 200
_RATING_FOR_LABEL = {label: rating for rating, label in RATING_LABELS.items()}

# How many of the most recent messages are resent to the model on every turn -- both for plain
# text history and (now) for any attachments among them. A message (and its attachments) ages out
# of real model visibility once it scrolls past this window, bounding both token cost and re-sent
# attachment byte volume. Shared with app/tutor_chat.py, which must resolve attachment bytes for the
# same window before calling in here (Tutor has no storage access of its own). The concept-capture
# chat has its own window, CONCEPT_CHAT_HISTORY_WINDOW in concept_capture.py.
TUTOR_HISTORY_WINDOW = 8

GRADE_INSTRUCTION = (
    "Before anything else, output one line in the exact form "
    "'GRADE: <Again|Hard|Good|Easy> | <one short sentence explaining why>' reflecting your "
    "current tentative assessment of the learner's understanding on the same scale as FSRS "
    "review ratings, then a blank line, then your reply. Always include this line, even when "
    "only asking a clarifying question."
)


class Tutor:
    def __init__(self, gateway: ModelGateway):
        self.gateway = gateway

    def stream_reply(
        self,
        *,
        concept: Dict,
        question: Dict,
        messages: List[Dict],
        concept_history: List[Dict],
        prior_attempts: List[Dict] = None,
        evaluator_notes: List[Dict] = None,
        attachments: Optional[List[Dict]] = None,
        idempotency_key: str,
    ) -> Iterable[Dict]:
        stream = self.gateway.stream_text(
            role="tutor",
            messages=[
                {"role": "system", "name": "concept_title", "content": concept["title"]},
                {"role": "system", "name": "question", "content": question["user_question_markdown"]},
                {"role": "system", "name": "concept_history_summary", "content": _summarize_history(concept_history)},
                {"role": "system", "name": "prior_attempts_summary", "content": _summarize_attempts(prior_attempts or [])},
                {"role": "system", "name": "evaluator_notes_summary", "content": _summarize_notes(evaluator_notes or [])},
                *[
                    {"role": item["role"], "name": "message", "content": item["content"]}
                    for item in messages[-TUTOR_HISTORY_WINDOW:]
                ],
            ],
            policy={"mode": "stub"},
            idempotency_key=idempotency_key,
            attachments=attachments,
        )
        return _extract_live_grade(stream)

def _extract_live_grade(stream: Iterable[Dict]) -> Iterable[Dict]:
    """Strips a leading 'GRADE: <label>' line from the streamed reply and reports it separately.

    Buffers only the small leading prefix (bounded by _GRADE_PREFIX_MAX_BUFFER); once resolved,
    every later delta passes through untouched. A reply that never emits a well-formed prefix
    degrades gracefully: the raw text is forwarded unchanged and the grade is reported as None.
    """
    buffer = ""
    resolved = False
    grade: Optional[Dict] = None
    clean_parts: List[str] = []
    for event in stream:
        if event["type"] != "text_delta":
            if not resolved and buffer:
                clean_parts.append(buffer)
                yield {"type": "text_delta", "text": buffer}
            yield {**event, "text": "".join(clean_parts), "grade": grade}
            continue
        if resolved:
            clean_parts.append(event["text"])
            yield event
            continue
        buffer += event["text"]
        match = _GRADE_PREFIX_RE.match(buffer)
        if match:
            label = match.group(1)
            rationale = (match.group(2) or "").strip()
            grade = {"rating": _RATING_FOR_LABEL[label], "label": label, "rationale_markdown": rationale}
            resolved = True
            remainder = buffer[match.end():]
            if remainder:
                clean_parts.append(remainder)
                yield {"type": "text_delta", "text": remainder}
        elif len(buffer) > _GRADE_PREFIX_MAX_BUFFER:
            resolved = True
            clean_parts.append(buffer)
            yield {"type": "text_delta", "text": buffer}


def _summarize_history(messages: List[Dict]) -> str:
    """Return compact same-concept tutor memory without injecting the full transcript."""
    if not messages:
        return "No prior tutor discussion for this concept."
    user_count = len([item for item in messages if item["role"] == "user"])
    assistant_count = len([item for item in messages if item["role"] == "assistant"])
    latest = messages[-1]["content"][:240]
    return f"{user_count} prior user messages, {assistant_count} prior tutor messages. Latest: {latest}"


def _summarize_attempts(attempts: List[Dict]) -> str:
    """Return a compact digest of prior formal attempts for the active question."""
    if not attempts:
        return "No prior formal attempts for this question."
    return "; ".join(f"attempt {item.get('attempt_number')}: {item.get('status')}" for item in attempts[-5:])


def _summarize_notes(notes: List[Dict]) -> str:
    """Return a compact digest of the concept's running evaluator ledger."""
    if not notes:
        return "No prior evaluator diagnosis for this concept."
    lines = []
    for note in notes[:5]:
        diagnosis = note.get("diagnosis") or {}
        gaps = ", ".join(diagnosis.get("gaps") or []) or "none noted"
        next_focus = diagnosis.get("next_focus") or "none noted"
        lines.append(f"{note.get('assessed_at')} [{note.get('label')}] gaps: {gaps}; next focus: {next_focus}")
    return "\n".join(lines)
