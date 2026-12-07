import unittest

from services.trainer.local_gateway import DeterministicModelGateway
from tests.sandbox import TestSandbox


class UnassignedConceptTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()
        self.addCleanup(self.sandbox.cleanup)
        self.app = self.sandbox.app(DeterministicModelGateway())

    def test_concept_created_with_no_deck_gets_no_generation_batch(self):
        result = self.app.create_concept(
            deck_id=None, title="Orphan", markdown="Body", idempotency_key="concept"
        )
        concept = result["concept"]
        self.assertIsNone(concept["deck_id"])
        self.assertIsNone(result["generation_batch"])
        self.assertIsNone(self.app.get_concept(concept["concept_id"])["active_question"])

    def test_list_concepts_includes_unassigned_and_deck_title(self):
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        assigned = self.app.create_concept(
            deck_id=deck["deck_id"], title="Assigned", markdown="Body", idempotency_key="c1"
        )["concept"]
        unassigned = self.app.create_concept(deck_id=None, title="Orphan", markdown="Body", idempotency_key="c2")[
            "concept"
        ]
        rows = {row["concept_id"]: row for row in self.app.list_concepts()["concepts"]}
        self.assertEqual(rows[assigned["concept_id"]]["deck_title"], "Notes")
        self.assertIsNone(rows[unassigned["concept_id"]]["deck_title"])

    def test_assigning_an_unassigned_concept_queues_generation_and_makes_it_reviewable(self):
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = self.app.create_concept(deck_id=None, title="Orphan", markdown="Body", idempotency_key="c1")[
            "concept"
        ]

        result = self.app.assign_concept_to_deck(
            concept_id=concept["concept_id"], deck_id=deck["deck_id"], idempotency_key="assign1"
        )
        self.assertEqual(result["concept"]["deck_id"], deck["deck_id"])

        self.app.process_generation_batches()
        self.assertIsNotNone(self.app.get_concept(concept["concept_id"])["active_question"])

    def test_unassigning_a_concept_removes_it_from_its_deck(self):
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = self.app.create_concept(
            deck_id=deck["deck_id"], title="Note", markdown="Body", idempotency_key="c1"
        )["concept"]

        result = self.app.assign_concept_to_deck(
            concept_id=concept["concept_id"], deck_id=None, idempotency_key="unassign1"
        )
        self.assertIsNone(result["concept"]["deck_id"])
        self.assertNotIn(
            concept["concept_id"],
            {row["concept_id"] for row in self.app.get_deck(deck["deck_id"])["concepts"]},
        )


if __name__ == "__main__":
    unittest.main()
