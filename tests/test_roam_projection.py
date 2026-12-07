import unittest

from services.trainer.local_gateway import DeterministicModelGateway
from services.trainer.projector import ProjectionError
from tests.sandbox import TestSandbox

NODE_A = (
    ":PROPERTIES:\n:ID:       node-a\n:END:\n"
    "#+title: Node A\n\nBody of node A, linking to [[id:node-b][Node B]].\n"
)
NODE_B = ":PROPERTIES:\n:ID:       node-b\n:END:\n#+title: Node B\n\nBody of node B.\n"


class RoamProjectionTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()
        self.addCleanup(self.sandbox.cleanup)
        self.app = self.sandbox.app(DeterministicModelGateway())

    def test_rebuild_without_resyncing_the_roam_folder_fails_loudly(self):
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = self.app.create_concept(
            deck_id=deck["deck_id"], title="Node A", markdown=NODE_A, idempotency_key="concept"
        )["concept"]
        self.assertEqual(concept["roam_node_id"], "node-a")

        with self.assertRaises(ProjectionError):
            self.app.rebuild_projection()

    def test_rebuild_with_no_roam_data_is_unaffected(self):
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        self.app.create_concept(
            deck_id=deck["deck_id"], title="Plain", markdown="Just a plain concept.", idempotency_key="concept"
        )
        self.app.rebuild_projection()  # must not raise

    def test_concept_roam_node_id_and_dependency_survive_rebuild(self):
        # Rebuild always wipes roam_nodes (it's not event-sourced -- see Projector.rebuild), so the
        # gate raises every time until the operator resyncs afterwards; what this test actually
        # checks is that the *other* projection tables (concepts, concept_roam_dependencies), which
        # replay straight from the event log, are still committed correctly despite the raise.
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = self.app.create_concept(
            deck_id=deck["deck_id"], title="Node A", markdown=NODE_A, idempotency_key="concept"
        )["concept"]

        with self.assertRaises(ProjectionError):
            self.app.rebuild_projection()

        self.assertEqual(
            self.app.store.one("SELECT roam_node_id FROM concepts WHERE concept_id = ?", (concept["concept_id"],))[
                "roam_node_id"
            ],
            "node-a",
        )
        deps = self.app.store.all(
            "SELECT * FROM concept_roam_dependencies WHERE concept_id = ?", (concept["concept_id"],)
        )
        self.assertEqual(deps, [{"concept_id": concept["concept_id"], "roam_node_id": "node-a"}])

    def test_question_roam_dependency_survives_rebuild(self):
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = self.app.create_concept(
            deck_id=deck["deck_id"], title="Node A", markdown=NODE_A, idempotency_key="concept"
        )["concept"]
        self.app.sync_roam_nodes(
            nodes=[{"path": "roam/a.org", "content": NODE_A}, {"path": "roam/b.org", "content": NODE_B}],
            idempotency_key="sync1",
        )
        self.app.process_generation_batches()
        question = self.app.get_concept(concept["concept_id"])["active_question"]
        self.assertIsNotNone(question)
        before = self.app.store.all(
            "SELECT * FROM question_roam_dependencies WHERE question_id = ?", (question["question_id"],)
        )
        self.assertNotEqual(before, [])  # sanity check the deterministic gateway actually linked a neighbor

        with self.assertRaises(ProjectionError):
            self.app.rebuild_projection()  # roam_nodes gets wiped again -- the gate is expected to fire

        after = self.app.store.all(
            "SELECT * FROM question_roam_dependencies WHERE question_id = ?", (question["question_id"],)
        )
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
