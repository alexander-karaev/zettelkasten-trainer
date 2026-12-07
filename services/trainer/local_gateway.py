import hashlib
from typing import Dict, Iterable, List, Optional

from .contracts import RATING_LABELS, SCHEDULING_CONTRACT
from .model_gateway import ModelGateway


class DeterministicModelGateway(ModelGateway):
    provider = "stub-local"
    model = "deterministic-stub-v1"

    def generate_structured(
        self,
        *,
        role: str,
        messages: List[Dict[str, str]],
        output_schema: str,
        policy: Dict[str, str],
        idempotency_key: str,
        attachments: Optional[List[Dict[str, str]]] = None,
    ) -> Dict:
        if role == "evaluator":
            return self._evaluate(messages, idempotency_key)
        if role == "question_generator":
            return self._generate_question(messages, idempotency_key)
        if role == "concept_drafter":
            return self._draft_concept(messages, idempotency_key, attachments)
        if role == "roam_impact_check":
            return self._check_roam_impact(messages, idempotency_key)
        raise ValueError(f"Unsupported structured role: {role}")

    def stream_text(
        self,
        *,
        role: str,
        messages: List[Dict[str, str]],
        policy: Dict[str, str],
        idempotency_key: str,
        attachments: Optional[List[Dict[str, str]]] = None,
    ) -> Iterable[Dict[str, str]]:
        if role not in ("tutor", "tutor_chat"):
            raise ValueError(f"Unsupported streaming role: {role}")
        attachment_note = _attachment_note(attachments)
        if role == "tutor":
            label = RATING_LABELS[_stub_tutor_rating(messages)]
            prefix = f"GRADE: {label} | Deterministic stub rationale for {label}.\n\n"
            body = f"Stub tutor: focus on the core idea, then answer in your own words.{attachment_note}"
            text = prefix + body
            for chunk in [prefix, "Stub tutor: ", "focus on the core idea, ", f"then answer in your own words.{attachment_note}"]:
                yield {"type": "text_delta", "text": chunk}
        else:
            text = f"Stub tutor: tell me more about the concept you want to capture.{attachment_note}"
            for chunk in ["Stub tutor: ", "tell me more about ", f"the concept you want to capture.{attachment_note}"]:
                yield {"type": "text_delta", "text": chunk}
        yield {
            "type": "message_completed",
            "text": text,
            "provenance": self._provenance(idempotency_key, text),
        }

    def _evaluate(self, messages: List[Dict[str, str]], idempotency_key: str) -> Dict:
        last_answer = _message_value(messages, "last_presentation_answer").strip()
        if not last_answer:
            # Mirrors the real evaluator's completeness check: nothing (or only whitespace) was
            # said in reply to the last time this question was shown -- ungraded, not a failure.
            return {
                "verdict": "ungraded",
                "ungraded_reason": "The reply to the last presentation was empty.",
                "user_feedback_markdown": "Deterministic stub assessment: ungraded (no reply to the last presentation).",
                "diagnosis": {
                    "demonstrated": [],
                    "gaps": [],
                    "next_focus": "answer the question before finishing",
                },
                "confidence": 1.0,
                "provenance": self._provenance(idempotency_key, last_answer),
            }
        answer = _message_value(messages, "answer").lower()
        if "again" in answer or "wrong" in answer:
            rating = 1
        elif "hard" in answer:
            rating = 2
        elif "easy" in answer:
            rating = 4
        else:
            rating = 3
        label = RATING_LABELS[rating]
        return {
            "verdict": "graded",
            "user_feedback_markdown": f"Deterministic stub assessment: `{label}`.",
            "diagnosis": {
                "demonstrated": ["submitted an explicit answer"],
                "gaps": [] if rating != 1 else ["answer did not demonstrate recall"],
                "next_focus": "stay close to the original concept basis" if rating == 1 else "vary the next prompt slightly",
            },
            "confidence": 1.0,
            "scheduling_signal": {
                "contract": SCHEDULING_CONTRACT,
                "rating": rating,
                "label": label,
            },
            "provenance": self._provenance(idempotency_key, answer),
        }

    def _generate_question(self, messages: List[Dict[str, str]], idempotency_key: str) -> Dict:
        title = _message_value(messages, "concept_title") or "this concept"
        body = _message_value(messages, "concept_markdown") or title
        digest = hashlib.sha256(f"{idempotency_key}:{body}".encode("utf-8")).hexdigest()[:8]
        return {
            "user_question_markdown": f"Explain `{title}` in your own words. Stub variant {digest}.",
            "hidden_reference_answer": f"A correct answer should explain the key idea from: {body[:240]}",
            "hidden_rubric": "Again: no recall. Hard: partial. Good: correct. Easy: correct with transfer.",
            "tested_aspect": "core meaning",
            "variation_type": "direct",
            "provenance": self._provenance(idempotency_key, body),
        }

    def _draft_concept(
        self, messages: List[Dict[str, str]], idempotency_key: str, attachments: Optional[List[Dict[str, str]]]
    ) -> Dict:
        transcript = _message_value(messages, "chat_transcript")
        user_lines = [line for line in transcript.splitlines() if line.startswith("user:")]
        title_source = user_lines[0][len("user:"):].strip() if user_lines else "Captured concept"
        count = len(attachments or [])
        attachment_note = f" (discussed with {count} attached file{'' if count == 1 else 's'})" if count else ""
        return {
            "title": (title_source[:80] or "Captured concept"),
            "markdown": f"Stub-drafted concept from the chat{attachment_note}:\n\n{transcript or title_source}",
            "provenance": self._provenance(idempotency_key, transcript),
        }

    def _check_roam_impact(self, messages: List[Dict[str, str]], idempotency_key: str) -> Dict:
        # Deterministic stand-in for real judgment: a change summary flagged "cosmetic" never
        # affects anything; anything else does. Mirrors _evaluate's keyword-driven convention so
        # tests can steer the verdict via the roam-node content they sync, not a test-only hook.
        summary = _message_value(messages, "roam_change_summary").lower()
        affected = "cosmetic" not in summary
        return {
            "affected": affected,
            "reason": "Cosmetic change only." if not affected else "The linked note's substance changed.",
            "provenance": self._provenance(idempotency_key, summary),
        }

    def _provenance(self, idempotency_key: str, content: str) -> Dict[str, str]:
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        return {
            "provider": self.provider,
            "model": self.model,
            "prompt_revision": "stub-prompts/v1",
            "request_hash": f"sha256:{hashlib.sha256(idempotency_key.encode('utf-8')).hexdigest()}",
            "response_hash": f"sha256:{digest}",
        }


def _attachment_note(attachments: Optional[List[Dict[str, str]]]) -> str:
    count = len(attachments or [])
    if not count:
        return ""
    return f" I can see {count} attached file{'' if count == 1 else 's'}."


def _message_value(messages: List[Dict[str, str]], name: str) -> str:
    for message in messages:
        if message.get("name") == name:
            return message.get("content", "")
    return ""


def _stub_tutor_rating(messages: List[Dict[str, str]]) -> int:
    """Deterministically derive a live grade from the learner's latest chat message."""
    latest_user = ""
    for message in reversed(messages):
        if message.get("role") == "user":
            latest_user = message.get("content", "")
            break
    lowered = latest_user.lower()
    if "again" in lowered or "wrong" in lowered or not lowered.strip():
        return 1
    if "hard" in lowered:
        return 2
    if "easy" in lowered:
        return 4
    return 3
