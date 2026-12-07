"""The concept-capture chat: talking through a new concept, then drafting it as a card the user
edits before saving. Not tutoring -- nothing here is graded (the review-session tutor is tutor.py)."""

from typing import Dict, Iterable, List, Optional

from .contracts import CONCEPT_DRAFT_SCHEMA, validate_concept_draft
from .model_gateway import ModelGateway

# How many of the most recent messages are resent to the model on every turn, attachments included
# (see TUTOR_HISTORY_WINDOW in tutor.py, which bounds the review-session tutor the same way).
CONCEPT_CHAT_HISTORY_WINDOW = 12


class ConceptCapture:
    def __init__(self, gateway: ModelGateway):
        self.gateway = gateway

    # Streams a reply for the standalone, non-review concept-capture chat. Unlike Tutor.stream_reply,
    # there is nothing to grade, so the raw gateway stream is returned as-is (no GRADE-line parsing).
    def stream_chat_reply(
        self,
        *,
        messages: List[Dict],
        holistic_notes: List[Dict] = None,
        current_draft: Optional[Dict[str, str]] = None,
        attachments: Optional[List[Dict]] = None,
        idempotency_key: str,
    ) -> Iterable[Dict]:
        return self.gateway.stream_text(
            role="tutor_chat",
            messages=[
                {"role": "system", "name": "holistic_notes_summary", "content": _summarize_holistic_notes(holistic_notes or [])},
                {"role": "system", "name": "current_draft_summary", "content": _summarize_draft(current_draft)},
                *[
                    {"role": item["role"], "name": "message", "content": item["content"]}
                    for item in messages[-CONCEPT_CHAT_HISTORY_WINDOW:]
                ],
            ],
            policy={"mode": "stub"},
            idempotency_key=idempotency_key,
            attachments=attachments,
        )

    # Turns a concept-capture chat transcript (and any discussed attachments) into a draft concept
    # the user reviews and edits before saving -- never auto-saved. When current_draft is given (the
    # user already has a draft open, possibly hand-edited beyond what the chat alone says), the
    # drafter revises that draft in light of the conversation instead of starting from scratch.
    def draft_concept(
        self,
        *,
        messages: List[Dict],
        current_draft: Optional[Dict[str, str]] = None,
        attachments: Optional[List[Dict]] = None,
        idempotency_key: str,
    ) -> Dict:
        transcript = "\n".join(f"{item['role']}: {item['content']}" for item in messages)
        result = self.gateway.generate_structured(
            role="concept_drafter",
            messages=[
                {"role": "system", "name": "chat_transcript", "content": transcript},
                {"role": "system", "name": "current_draft_summary", "content": _summarize_draft(current_draft)},
            ],
            output_schema=CONCEPT_DRAFT_SCHEMA,
            policy={"mode": "stub"},
            idempotency_key=idempotency_key,
            attachments=attachments,
        )
        draft = {"schema": CONCEPT_DRAFT_SCHEMA, **result}
        return validate_concept_draft(draft)


def _summarize_draft(current_draft: Optional[Dict[str, str]]) -> str:
    """Describes the user's current (possibly hand-edited) draft, if one is open, so a continued
    chat or a re-draft is grounded in what's actually in the editable fields right now, not just
    the original chat transcript."""
    if not current_draft or not (current_draft.get("title") or current_draft.get("markdown")):
        return "No draft is open yet."
    return f"Title: {current_draft.get('title', '')}\n\n{current_draft.get('markdown', '')}"


def _summarize_holistic_notes(notes: List[Dict]) -> str:
    """Return a compact cross-concept digest of recent evaluator diagnoses, for the capture chat."""
    if not notes:
        return "No prior evaluator diagnosis across any concept yet."
    lines = []
    for note in notes[:10]:
        diagnosis = note.get("diagnosis") or {}
        gaps = ", ".join(diagnosis.get("gaps") or []) or "none noted"
        next_focus = diagnosis.get("next_focus") or "none noted"
        lines.append(f"{note.get('assessed_at')} [{note.get('concept_title')}, {note.get('label')}] gaps: {gaps}; next focus: {next_focus}")
    return "\n".join(lines)
