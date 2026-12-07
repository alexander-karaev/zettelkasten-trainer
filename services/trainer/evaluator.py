from typing import Dict, List

from .contracts import ASSESSMENT_SCHEMA, validate_assessment
from .ids import new_id
from .model_gateway import ModelGateway
from .timeutils import utc_now_iso

# How many of the chat's latest messages the grader reads, files included. Enough for any normal
# chat about one concept; only a guard against an edge case of hundreds of messages.
EVALUATOR_HISTORY_WINDOW = 25

class Evaluator:
    def __init__(self, gateway: ModelGateway):
        self.gateway = gateway

    def assess(
        self,
        *,
        attempt: Dict,
        concept: Dict,
        question: Dict,
        tutor_messages: List[Dict],
        prior_attempts: List[Dict],
        last_presentation_answer_markdown: str,
        attachments: List[Dict] = None,
        idempotency_key: str,
    ) -> Dict:
        gateway_result = self.gateway.generate_structured(
            role="evaluator",
            messages=[
                {"role": "system", "name": "concept_title", "content": concept["title"]},
                {"role": "system", "name": "question", "content": question["user_question_markdown"]},
                {"role": "user", "name": "answer", "content": attempt["answer_markdown"]},
                # Scoped to only the most recent time this question was shown -- used solely to
                # judge whether that last reply is complete enough to grade at all, independent of
                # how much was discussed earlier (see the "evaluator" system prompt).
                {"role": "user", "name": "last_presentation_answer", "content": last_presentation_answer_markdown},
                {"role": "system", "name": "assistance", "content": _summarize_assistance(tutor_messages)},
                {"role": "system", "name": "prior_attempts", "content": str(len(prior_attempts))},
            ],
            output_schema=ASSESSMENT_SCHEMA,
            policy={"mode": "stub"},
            idempotency_key=idempotency_key,
            # Any images/PDFs the user discussed recently, handed over as reference material --
            # the evaluator may have been asked to judge an answer that leaned on one of them.
            attachments=attachments,
        )
        if gateway_result.get("verdict") == "ungraded":
            # The tool schema always asks for a rating (see _tool_schema_for_role); an ungraded
            # verdict's is meaningless and must not reach scheduling.
            gateway_result = {k: v for k, v in gateway_result.items() if k != "scheduling_signal"}
        assessment = {
            "schema": ASSESSMENT_SCHEMA,
            "assessment_id": new_id(),
            "attempt_id": attempt["attempt_id"],
            "concept_id": attempt["concept_id"],
            "question_id": attempt["question_id"],
            "assessed_at": utc_now_iso(),
            **gateway_result,
        }
        return validate_assessment(assessment)


# The chat about this concept, up to its last EVALUATOR_HISTORY_WINDOW messages: the grade must
# take into account what the learner wrote and was told.
def _summarize_assistance(messages: List[Dict]) -> str:
    return "\n".join(f"{item['role']}: {item['content']}" for item in messages[-EVALUATOR_HISTORY_WINDOW:])

