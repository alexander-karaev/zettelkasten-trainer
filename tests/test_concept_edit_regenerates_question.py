import unittest

from services.trainer.local_gateway import DeterministicModelGateway
from tests.sandbox import TestSandbox


class ConceptEditRegeneratesQuestionTests(unittest.TestCase):
    # Regression test: editing a concept stales its active question, but staling alone never queued
    # the replacement for generation -- the worker had nothing telling it to act, so the concept was
    # left with no active question until some unrelated review session happened to touch it.
    def test_editing_a_concept_queues_and_generates_a_replacement_question(self):
        sandbox = TestSandbox().start()
        self.addCleanup(sandbox.cleanup)
        app = sandbox.app(DeterministicModelGateway())
        deck = app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = app.create_concept(
            deck_id=deck["deck_id"], title="Original", markdown="Original body.", idempotency_key="concept"
        )["concept"]

        app.process_generation_batches()
        original_question = app.get_concept(concept["concept_id"])["active_question"]
        self.assertIsNotNone(original_question)

        app.update_concept(
            concept_id=concept["concept_id"], title="Original", markdown="Updated body.", idempotency_key="update"
        )
        self.assertIsNone(app.get_concept(concept["concept_id"])["active_question"])

        app.process_generation_batches()
        replacement_question = app.get_concept(concept["concept_id"])["active_question"]
        self.assertIsNotNone(replacement_question)
        self.assertNotEqual(replacement_question["question_id"], original_question["question_id"])


if __name__ == "__main__":
    unittest.main()
