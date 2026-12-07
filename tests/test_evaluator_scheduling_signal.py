import unittest

from services.trainer.anthropic_gateway import _tool_schema_for_role
from services.trainer.contracts import SCHEDULING_CONTRACT
from services.trainer.evaluator import Evaluator

SIGNAL = {"contract": SCHEDULING_CONTRACT, "rating": 3, "label": "Good"}


class FixedGateway:
    def __init__(self, result):
        self.result = result

    def generate_structured(self, **kwargs):
        return dict(self.result)


def assess(result):
    return Evaluator(FixedGateway(result)).assess(
        attempt={"attempt_id": "a", "concept_id": "c", "question_id": "q", "answer_markdown": "x"},
        concept={"title": "T"},
        question={"user_question_markdown": "Q"},
        tutor_messages=[],
        prior_attempts=[],
        last_presentation_answer_markdown="x",
        idempotency_key="k",
    )


def model_result(verdict):
    return {
        "verdict": verdict,
        "diagnosis": {"demonstrated": [], "gaps": [], "next_focus": ""},
        "confidence": 0.8,
        "scheduling_signal": dict(SIGNAL),
        "user_feedback_markdown": "Feedback.",
        "provenance": {"model": "test"},
    }


class EvaluatorSchedulingSignalTests(unittest.TestCase):
    def test_the_tool_schema_requires_a_scheduling_signal(self):
        # Strict tool use only guarantees required fields; optional, the model left it out of a
        # "graded" verdict and the grade failed.
        self.assertIn("scheduling_signal", _tool_schema_for_role("evaluator")["required"])

    def test_a_graded_verdict_keeps_its_signal(self):
        self.assertEqual(assess(model_result("graded"))["scheduling_signal"], SIGNAL)

    def test_an_ungraded_verdict_drops_the_signal_it_was_made_to_give(self):
        assessment = assess({**model_result("ungraded"), "ungraded_reason": "Cut off."})
        self.assertNotIn("scheduling_signal", assessment)


if __name__ == "__main__":
    unittest.main()
