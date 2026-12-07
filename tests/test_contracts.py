import unittest

from services.trainer.contracts import ContractError, validate_assessment, validate_scheduling_signal
from services.trainer.ids import new_id
from services.trainer.timeutils import utc_now_iso


class ContractTests(unittest.TestCase):
    # Validates the minimal assessment payload accepted by the V1 contract.
    def test_valid_assessment_contract(self):
        # Build the smallest complete assessment shape with a compatible scheduler signal.
        payload = {
            "schema": "trainer.assessment/v1",
            "assessment_id": new_id(),
            "attempt_id": new_id(),
            "concept_id": new_id(),
            "question_id": new_id(),
            "assessed_at": utc_now_iso(),
            "user_feedback_markdown": "ok",
            "diagnosis": {"demonstrated": [], "gaps": [], "next_focus": "basis"},
            "confidence": 1.0,
            "verdict": "graded",
            "scheduling_signal": {
                "contract": "trainer.fsrs-rating/v1",
                "rating": 3,
                "label": "Good",
            },
            "provenance": {},
        }

        # Contract validation should preserve a valid payload unchanged.
        self.assertEqual(validate_assessment(payload), payload)

    # An ungraded assessment (the last presentation's reply was too incomplete to judge) must omit
    # scheduling_signal entirely rather than inventing a rating for it.
    def test_valid_ungraded_assessment_contract(self):
        payload = {
            "schema": "trainer.assessment/v1",
            "assessment_id": new_id(),
            "attempt_id": new_id(),
            "concept_id": new_id(),
            "question_id": new_id(),
            "assessed_at": utc_now_iso(),
            "user_feedback_markdown": "Looks like you were interrupted -- try again next time.",
            "diagnosis": {"demonstrated": [], "gaps": [], "next_focus": "basis"},
            "confidence": 1.0,
            "verdict": "ungraded",
            "ungraded_reason": "The last reply was a single interrupted sentence.",
            "provenance": {},
        }
        self.assertEqual(validate_assessment(payload), payload)

    # A graded assessment must actually include a scheduling_signal.
    def test_graded_assessment_without_scheduling_signal_rejected(self):
        payload = {
            "schema": "trainer.assessment/v1",
            "assessment_id": new_id(),
            "attempt_id": new_id(),
            "concept_id": new_id(),
            "question_id": new_id(),
            "assessed_at": utc_now_iso(),
            "user_feedback_markdown": "ok",
            "diagnosis": {"demonstrated": [], "gaps": [], "next_focus": "basis"},
            "confidence": 1.0,
            "verdict": "graded",
            "provenance": {},
        }
        with self.assertRaises(ContractError):
            validate_assessment(payload)

    # An ungraded assessment must not smuggle in a scheduling_signal.
    def test_ungraded_assessment_with_scheduling_signal_rejected(self):
        payload = {
            "schema": "trainer.assessment/v1",
            "assessment_id": new_id(),
            "attempt_id": new_id(),
            "concept_id": new_id(),
            "question_id": new_id(),
            "assessed_at": utc_now_iso(),
            "user_feedback_markdown": "ok",
            "diagnosis": {"demonstrated": [], "gaps": [], "next_focus": "basis"},
            "confidence": 1.0,
            "verdict": "ungraded",
            "scheduling_signal": {
                "contract": "trainer.fsrs-rating/v1",
                "rating": 3,
                "label": "Good",
            },
            "provenance": {},
        }
        with self.assertRaises(ContractError):
            validate_assessment(payload)

    # Ensures scheduler contract versions are rejected before scheduling.
    def test_unsupported_scheduler_contract_rejected(self):
        # A future or unknown scheduling contract must fail loudly.
        with self.assertRaises(ContractError):
            validate_scheduling_signal(
                {
                    "contract": "trainer.fsrs-rating/v2",
                    "rating": 3,
                    "label": "Good",
                }
            )

    # Ensures a rating cannot claim a label from a different FSRS grade.
    def test_rating_label_mismatch_rejected(self):
        # The numeric rating and human label must describe the same scheduler grade.
        with self.assertRaises(ContractError):
            validate_scheduling_signal(
                {
                    "contract": "trainer.fsrs-rating/v1",
                    "rating": 1,
                    "label": "Good",
                }
            )


if __name__ == "__main__":
    unittest.main()
