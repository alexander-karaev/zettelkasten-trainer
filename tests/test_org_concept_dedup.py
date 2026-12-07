import unittest

from services.trainer.application import AppError, TrainerApp
from services.trainer.local_gateway import DeterministicModelGateway
from services.trainer.runtime_log import RuntimeLogger
from tests.sandbox import TestSandbox

NODE_A = ":PROPERTIES:\n:ID:       node-a\n:END:\n#+title: Node A\n\nBody of node A.\n"


class FakeDropboxGateway:
    """Configured double whose upload always fails -- used only to put a promoted concept into the
    real "pending, fake path" state without actually reaching Dropbox (see
    test_dedupe_removes_redundant_md_only_for_real_org_backed_concepts)."""

    configured = True

    def upload(self, path: str, content: str) -> None:
        from services.trainer.dropbox_gateway import DropboxError

        raise DropboxError("simulated failure")


class OrgConceptDedupTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()
        self.addCleanup(self.sandbox.cleanup)
        self.app = self.sandbox.app(DeterministicModelGateway())

    def _md_path(self, concept_id):
        return self.app.git_writer.repo_path / "concepts" / f"{concept_id}.md"

    def _sync_node_a(self):
        self.app.sync_roam_nodes(
            nodes=[{"path": "node-a.org", "content": NODE_A}], idempotency_key="sync-node-a"
        )

    def test_creating_an_org_backed_concept_writes_no_redundant_md(self):
        self._sync_node_a()
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = self.app.create_concept(
            deck_id=deck["deck_id"], title="Node A", markdown=NODE_A, idempotency_key="concept"
        )["concept"]
        self.assertEqual(concept["roam_node_id"], "node-a")
        self.assertFalse(self._md_path(concept["concept_id"]).exists())
        # content is still correctly projected and queryable, just not duplicated as a file
        stored = self.app.get_concept(concept["concept_id"])["concept"]
        self.assertEqual(stored["markdown"], NODE_A)

    def test_editing_an_org_backed_concept_is_refused_not_just_mdless(self):
        # Superseded by the org-roam editing lock: an org-backed concept can no longer be edited
        # through the app at all, so there's no "still writes no .md" case left to check -- the
        # edit itself never runs.
        self._sync_node_a()
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = self.app.create_concept(
            deck_id=deck["deck_id"], title="Node A", markdown=NODE_A, idempotency_key="concept"
        )["concept"]
        with self.assertRaises(AppError):
            self.app.update_concept(
                concept_id=concept["concept_id"],
                title="Node A, edited",
                markdown=NODE_A + "\nMore detail.\n",
                idempotency_key="edit",
            )
        self.assertFalse(self._md_path(concept["concept_id"]).exists())

    def test_a_hand_typed_id_with_no_synced_roam_node_still_gets_its_md_file(self):
        # `:ID:` text alone doesn't make a node real -- only a completed sync does. Skipping the
        # .md write here would leave a dangling reference with no reachable copy of the content.
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = self.app.create_concept(
            deck_id=deck["deck_id"], title="Node A", markdown=NODE_A, idempotency_key="concept"
        )["concept"]
        self.assertEqual(concept["roam_node_id"], "node-a")
        self.assertTrue(self._md_path(concept["concept_id"]).exists())

    def test_org_backed_concept_content_survives_rebuild_despite_no_md_file(self):
        # The whole point of scoping this to the file layout only: the event
        # payload still carries the markdown, so rebuild is unaffected even with no .md on disk.
        self._sync_node_a()
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = self.app.create_concept(
            deck_id=deck["deck_id"], title="Node A", markdown=NODE_A, idempotency_key="concept"
        )["concept"]

        from services.trainer.projector import ProjectionError

        with self.assertRaises(ProjectionError):  # roam graph gate, unrelated to this fix
            self.app.rebuild_projection()

        rebuilt = self.app.get_concept(concept["concept_id"])["concept"]
        self.assertEqual(rebuilt["markdown"], NODE_A)
        self.assertEqual(rebuilt["title"], "Node A")

    def test_a_plain_concept_still_gets_its_md_file(self):
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = self.app.create_concept(
            deck_id=deck["deck_id"], title="Plain", markdown="Just a plain concept.", idempotency_key="concept"
        )["concept"]
        self.assertIsNone(concept["roam_node_id"])
        self.assertTrue(self._md_path(concept["concept_id"]).exists())

    def test_dedupe_removes_redundant_md_only_for_real_org_backed_concepts(self):
        self._sync_node_a()
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        org_concept = self.app.create_concept(
            deck_id=deck["deck_id"], title="Node A", markdown=NODE_A, idempotency_key="org-concept"
        )["concept"]
        # Simulate a pre-fix install where this org-backed concept already has a redundant .md.
        self.app.git_writer.write_concept(org_concept, None)
        self.assertTrue(self._md_path(org_concept["concept_id"]).exists())

        # A promoted-but-still-pending concept (Dropbox configured but failing) keeps its .md until
        # sync actually lands -- needs its own app instance, since promotion now requires Dropbox
        # configured at all (the sandbox default has none).
        paths = self.sandbox.paths("dropbox")
        dropbox_app = TrainerApp(
            str(paths["db_path"]),
            str(paths["repo_path"]),
            gateway=DeterministicModelGateway(),
            runtime_log=RuntimeLogger(str(paths["log_dir"])),
            dropbox=FakeDropboxGateway(),
            dropbox_roam_folder="/notes/roam",
        )
        promoted_deck = dropbox_app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        promoted_concept = dropbox_app.create_concept(
            deck_id=promoted_deck["deck_id"], title="Plain", markdown="Plain body.", idempotency_key="plain-concept"
        )["concept"]
        dropbox_app.promote_concept_to_roam_node(concept_id=promoted_concept["concept_id"], idempotency_key="promote")
        promoted_md_path = dropbox_app.git_writer.repo_path / "concepts" / f"{promoted_concept['concept_id']}.md"
        self.assertTrue(promoted_md_path.exists())

        result = self.app.dedupe_org_backed_concept_files()
        dropbox_app.dedupe_org_backed_concept_files()

        self.assertEqual(result["removed_concept_ids"], [org_concept["concept_id"]])
        self.assertFalse(self._md_path(org_concept["concept_id"]).exists())
        self.assertTrue(promoted_md_path.exists())


if __name__ == "__main__":
    unittest.main()
