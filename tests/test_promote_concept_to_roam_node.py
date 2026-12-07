import unittest

from services.trainer.application import TrainerApp
from services.trainer.local_gateway import DeterministicModelGateway
from services.trainer.runtime_log import RuntimeLogger
from tests.sandbox import TestSandbox


class FakeDropboxGateway:
    """Minimal configured double -- promotion now requires Dropbox configured at all; these tests
    care about the promotion mechanics, not the upload content (see test_roam_dropbox_sync.py)."""

    configured = True

    def upload(self, path: str, content: str) -> None:
        pass


class PromoteConceptToRoamNodeTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()
        self.addCleanup(self.sandbox.cleanup)
        paths = self.sandbox.paths("default")
        self.app = TrainerApp(
            str(paths["db_path"]),
            str(paths["repo_path"]),
            gateway=DeterministicModelGateway(),
            runtime_log=RuntimeLogger(str(paths["log_dir"])),
            dropbox=FakeDropboxGateway(),
            dropbox_roam_folder="/notes/roam",
        )

    def test_promoting_a_concept_creates_a_linkless_roam_node(self):
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = self.app.create_concept(
            deck_id=deck["deck_id"], title="Osmosis", markdown="Water moves across membranes.", idempotency_key="c1"
        )["concept"]
        self.assertIsNone(concept["roam_node_id"])

        result = self.app.promote_concept_to_roam_node(concept_id=concept["concept_id"], idempotency_key="promote1")
        node_id = result["concept"]["roam_node_id"]
        self.assertIsNotNone(node_id)

        node = self.app.get_roam_node(node_id)["node"]
        self.assertEqual(node["title"], "Osmosis")
        self.assertEqual(node["markdown"], "Water moves across membranes.")

        graph = self.app.get_roam_node_graph(node_id, radius=1)
        self.assertEqual(graph["edges"], [])

        stored = self.app.get_concept(concept["concept_id"])["concept"]
        self.assertEqual(stored["roam_node_id"], node_id)

    def test_promoting_an_already_promoted_concept_is_a_noop(self):
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = self.app.create_concept(
            deck_id=deck["deck_id"], title="Osmosis", markdown="Body", idempotency_key="c1"
        )["concept"]

        first = self.app.promote_concept_to_roam_node(concept_id=concept["concept_id"], idempotency_key="promote1")
        second = self.app.promote_concept_to_roam_node(concept_id=concept["concept_id"], idempotency_key="promote2")
        self.assertEqual(first["concept"]["roam_node_id"], second["concept"]["roam_node_id"])


if __name__ == "__main__":
    unittest.main()
