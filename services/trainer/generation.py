from typing import Dict, List

from .contracts import PREPARED_QUESTION_SCHEMA, validate_prepared_question
from .ids import new_id
from .model_gateway import ModelGateway
from .timeutils import utc_now_iso


class QuestionGenerator:
    def __init__(self, gateway: ModelGateway):
        self.gateway = gateway

    def generate(
        self,
        *,
        concept: Dict,
        source_revision: str,
        history: List[Dict],
        evaluator_notes: List[Dict] = None,
        connected_notes: List[Dict] = None,
        idempotency_key: str,
    ) -> Dict:
        messages = [
            {"role": "system", "name": "concept_title", "content": concept["title"]},
            {"role": "system", "name": "concept_markdown", "content": concept["markdown"]},
            {"role": "system", "name": "question_history_count", "content": str(len(history))},
            {"role": "system", "name": "evaluator_notes_summary", "content": _summarize_notes(evaluator_notes or [])},
        ]
        # Only present for concepts sourced from an org-roam node -- lets the question draw on
        # directly-linked notes (e.g. a definition the concept assumes) without converting every
        # linked node into its own concept.
        if connected_notes:
            messages.append(
                {"role": "system", "name": "connected_roam_notes", "content": _summarize_connected_notes(connected_notes)}
            )
        result = self.gateway.generate_structured(
            role="question_generator",
            messages=messages,
            output_schema=PREPARED_QUESTION_SCHEMA,
            policy={"mode": "stub"},
            idempotency_key=idempotency_key,
        )
        question = {
            "schema": PREPARED_QUESTION_SCHEMA,
            "question_id": new_id(),
            "primary_concept_id": concept["concept_id"],
            "secondary_concept_ids": [],
            "source_revision": source_revision,
            "created_at": utc_now_iso(),
            **result,
            # Recorded even though it's not part of the question contract itself -- lets a later
            # change to one of these specific roam nodes find and re-evaluate this exact question.
            # Placed after **result so a (would-be coincidental) same-named gateway field can never
            # silently shadow it.
            "connected_roam_node_ids": [note["node_id"] for note in (connected_notes or [])],
        }
        return validate_prepared_question(question)


def _summarize_connected_notes(notes: List[Dict]) -> str:
    """Return a compact digest of the concept's directly-linked roam notes."""
    lines = []
    for note in notes:
        excerpt = (note.get("excerpt") or "").strip().replace("\n", " ")
        lines.append(f"- {note['title']}: {excerpt}")
    return "\n".join(lines)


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

