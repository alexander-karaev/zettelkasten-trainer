import unittest

from services.trainer.application import AppError, TrainerApp
from services.trainer.dropbox_gateway import DropboxError, dropbox_path
from services.trainer.ids import new_id
from services.trainer.local_gateway import DeterministicModelGateway
from services.trainer.org_metadata import content_hash as roam_content_hash
from services.trainer.projector import ProjectionError
from services.trainer.runtime_log import RuntimeLogger
from tests.sandbox import TestSandbox

ROAM_FOLDER = "/notes/roam"


class FakeDropboxGateway:
    """A deterministic test double -- records every upload and can be told to fail everything,
    mirroring the ForceLabelEvaluatorGateway pattern used elsewhere in this test suite."""

    configured = True

    def __init__(self, fail_all: bool = False):
        self.uploads = []
        self.fail_all = fail_all

    def upload(self, path: str, content: str) -> None:
        if self.fail_all:
            raise DropboxError(f"simulated failure for {path}")
        self.uploads.append((path, content))


class RoamDropboxSyncTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()
        self.addCleanup(self.sandbox.cleanup)

    def _build_app(self, dropbox=None, roam_folder=ROAM_FOLDER, name="default"):
        paths = self.sandbox.paths(name)
        return TrainerApp(
            str(paths["db_path"]),
            str(paths["repo_path"]),
            gateway=DeterministicModelGateway(),
            runtime_log=RuntimeLogger(str(paths["log_dir"])),
            dropbox=dropbox,
            dropbox_roam_folder=roam_folder,
        )

    def _md_path(self, app, concept_id):
        return app.git_writer.repo_path / "concepts" / f"{concept_id}.md"

    def _pending(self, app, concept_id):
        return app.store.one(
            "SELECT roam_dropbox_sync_pending FROM concepts WHERE concept_id = ?", (concept_id,)
        )["roam_dropbox_sync_pending"]

    # Constructs the DB/git state a concept promoted before the org-roam editing lock and the
    # Dropbox-configured promote guard both existed would be in: roam_node_id set, an internal
    # fake-path roam_nodes row, no real .org file anywhere. Used only by the two migration tests
    # below, which are specifically about recovering that legacy state -- promote_concept_to_roam_node
    # itself now refuses to create it (see test_promote_refuses_when_dropbox_is_not_configured).
    def _legacy_promote_with_no_dropbox(self, app, concept):
        node_id = new_id()
        now = "2026-01-01T00:00:00Z"
        node = {
            "node_id": node_id,
            "title": concept["title"],
            "file_path": f"concepts/{concept['concept_id']}.md",
            "content_hash": roam_content_hash(concept["markdown"]),
            "markdown": concept["markdown"],
            "links": [],
        }
        app.git_writer.write_roam_node(node)
        with app.store.connect() as conn:
            conn.execute(
                """
                INSERT INTO roam_nodes (node_id, title, file_path, content_hash, markdown, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (node_id, node["title"], node["file_path"], node["content_hash"], node["markdown"], now, now),
            )
            conn.execute("UPDATE concepts SET roam_node_id = ? WHERE concept_id = ?", (node_id, concept["concept_id"]))
            conn.execute(
                "INSERT OR IGNORE INTO concept_roam_dependencies (concept_id, roam_node_id) VALUES (?, ?)",
                (concept["concept_id"], node_id),
            )
        return node_id

    def test_promote_refuses_when_dropbox_is_not_configured(self):
        app = self.sandbox.app(DeterministicModelGateway())  # default: NullDropboxGateway
        deck = app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = app.create_concept(
            deck_id=deck["deck_id"], title="Plain", markdown="Plain body.", idempotency_key="concept"
        )["concept"]

        with self.assertRaises(AppError):
            app.promote_concept_to_roam_node(concept_id=concept["concept_id"], idempotency_key="promote")

        reloaded = app.get_concept(concept["concept_id"])["concept"]
        self.assertIsNone(reloaded["roam_node_id"])
        self.assertTrue(self._md_path(app, concept["concept_id"]).exists())

    def test_promote_with_a_successful_sync_removes_the_redundant_md(self):
        dropbox = FakeDropboxGateway()
        app = self._build_app(dropbox)
        deck = app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = app.create_concept(
            deck_id=deck["deck_id"], title="Plain", markdown="Plain body.", idempotency_key="concept"
        )["concept"]
        self.assertTrue(self._md_path(app, concept["concept_id"]).exists())

        result = app.promote_concept_to_roam_node(concept_id=concept["concept_id"], idempotency_key="promote")
        node_id = result["concept"]["roam_node_id"]

        self.assertEqual(len(dropbox.uploads), 1)
        uploaded_path, uploaded_content = dropbox.uploads[0]
        self.assertEqual(uploaded_path, dropbox_path(ROAM_FOLDER, node_id))
        self.assertIn("Plain body.", uploaded_content)
        self.assertFalse(self._md_path(app, concept["concept_id"]).exists())
        node = app.store.one("SELECT file_path FROM roam_nodes WHERE node_id = ?", (node_id,))
        self.assertEqual(node["file_path"], dropbox_path(ROAM_FOLDER, node_id))
        self.assertEqual(self._pending(app, concept["concept_id"]), 0)

    def test_promote_with_a_failed_sync_queues_a_retry_and_keeps_the_md(self):
        dropbox = FakeDropboxGateway(fail_all=True)
        app = self._build_app(dropbox)
        deck = app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = app.create_concept(
            deck_id=deck["deck_id"], title="Plain", markdown="Plain body.", idempotency_key="concept"
        )["concept"]

        result = app.promote_concept_to_roam_node(concept_id=concept["concept_id"], idempotency_key="promote")
        node_id = result["concept"]["roam_node_id"]

        self.assertEqual(dropbox.uploads, [])
        self.assertTrue(self._md_path(app, concept["concept_id"]).exists())
        self.assertEqual(self._pending(app, concept["concept_id"]), 1)
        node = app.store.one("SELECT file_path FROM roam_nodes WHERE node_id = ?", (node_id,))
        self.assertEqual(node["file_path"], f"concepts/{concept['concept_id']}.md")

    def test_pending_flag_survives_rebuild(self):
        dropbox = FakeDropboxGateway(fail_all=True)
        app = self._build_app(dropbox)
        deck = app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = app.create_concept(
            deck_id=deck["deck_id"], title="Plain", markdown="Plain body.", idempotency_key="concept"
        )["concept"]
        app.promote_concept_to_roam_node(concept_id=concept["concept_id"], idempotency_key="promote")
        self.assertEqual(self._pending(app, concept["concept_id"]), 1)

        # Promotion links a roam dependency, so this is the usual roam rebuild gate --
        # unrelated to and unaffected by the pending-flag logic this test is actually checking.
        with self.assertRaises(ProjectionError):
            app.rebuild_projection()

        self.assertEqual(self._pending(app, concept["concept_id"]), 1)

    def test_editing_a_synced_concept_is_refused(self):
        dropbox = FakeDropboxGateway()
        app = self._build_app(dropbox)
        deck = app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = app.create_concept(
            deck_id=deck["deck_id"], title="Plain", markdown="Plain body.", idempotency_key="concept"
        )["concept"]
        app.promote_concept_to_roam_node(concept_id=concept["concept_id"], idempotency_key="promote")
        self.assertEqual(len(dropbox.uploads), 1)

        with self.assertRaises(AppError):
            app.update_concept(
                concept_id=concept["concept_id"], title="Plain", markdown="Edited body.", idempotency_key="edit"
            )

        self.assertEqual(len(dropbox.uploads), 1)  # no second push -- the edit never ran
        reloaded = app.get_concept(concept["concept_id"])["concept"]
        self.assertEqual(reloaded["markdown"], "Plain body.")

    def test_editing_a_still_pending_concept_is_also_refused(self):
        # Locking at promotion, not at confirmed sync, is the whole point: a concept must not be
        # editable during the pending window either, or an offline-queued edit right after an
        # offline-queued promote could land before this device ever learns the sync landed.
        dropbox = FakeDropboxGateway(fail_all=True)
        app = self._build_app(dropbox)
        deck = app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = app.create_concept(
            deck_id=deck["deck_id"], title="Plain", markdown="Plain body.", idempotency_key="concept"
        )["concept"]
        app.promote_concept_to_roam_node(concept_id=concept["concept_id"], idempotency_key="promote")
        self.assertEqual(self._pending(app, concept["concept_id"]), 1)

        with self.assertRaises(AppError):
            app.update_concept(
                concept_id=concept["concept_id"], title="Plain", markdown="Edited while pending.", idempotency_key="edit"
            )

        reloaded = app.get_concept(concept["concept_id"])["concept"]
        self.assertEqual(reloaded["markdown"], "Plain body.")

    def test_worker_drains_the_retry_queue_once_dropbox_is_reachable(self):
        dropbox = FakeDropboxGateway(fail_all=True)
        app = self._build_app(dropbox)
        deck = app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = app.create_concept(
            deck_id=deck["deck_id"], title="Plain", markdown="Plain body.", idempotency_key="concept"
        )["concept"]
        app.promote_concept_to_roam_node(concept_id=concept["concept_id"], idempotency_key="promote")
        self.assertEqual(self._pending(app, concept["concept_id"]), 1)

        dropbox.fail_all = False
        result = app.sync_pending_roam_dropbox_concepts()

        self.assertEqual(result["resolved_concept_ids"], [concept["concept_id"]])
        self.assertEqual(self._pending(app, concept["concept_id"]), 0)
        self.assertFalse(self._md_path(app, concept["concept_id"]).exists())

    def test_worker_leaves_still_failing_concepts_pending(self):
        dropbox = FakeDropboxGateway(fail_all=True)
        app = self._build_app(dropbox)
        deck = app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = app.create_concept(
            deck_id=deck["deck_id"], title="Plain", markdown="Plain body.", idempotency_key="concept"
        )["concept"]
        app.promote_concept_to_roam_node(concept_id=concept["concept_id"], idempotency_key="promote")

        result = app.sync_pending_roam_dropbox_concepts()

        self.assertEqual(result["resolved_concept_ids"], [])
        self.assertEqual(self._pending(app, concept["concept_id"]), 1)

    def test_worker_is_a_noop_when_dropbox_is_not_configured(self):
        app = self.sandbox.app(DeterministicModelGateway())
        result = app.sync_pending_roam_dropbox_concepts()
        self.assertEqual(result, {"resolved_concept_ids": []})

    def test_migration_syncs_an_already_promoted_concept_that_predates_the_pending_flag(self):
        # Simulates a concept promoted before this mechanism -- and before the Dropbox-configured
        # promote guard -- existed: roam_node_id set, internal fake-path roam_nodes row, no real
        # .org file, and never gets a roam_dropbox_sync_pending=1, unlike a live failure would.
        # promote_concept_to_roam_node itself can no longer create this state (it requires Dropbox
        # configured), hence the direct DB/git setup instead of calling it.
        app = self.sandbox.app(DeterministicModelGateway())
        deck = app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = app.create_concept(
            deck_id=deck["deck_id"], title="Plain", markdown="Plain body.", idempotency_key="concept"
        )["concept"]
        self._legacy_promote_with_no_dropbox(app, concept)
        self.assertEqual(self._pending(app, concept["concept_id"]), 0)
        self.assertTrue(self._md_path(app, concept["concept_id"]).exists())

        # Now give this same app a working Dropbox gateway and run the one-time migration.
        dropbox = FakeDropboxGateway()
        app.dropbox = dropbox
        app.dropbox_roam_folder = ROAM_FOLDER
        result = app.migrate_promoted_concepts_to_dropbox()

        self.assertEqual(result["synced_concept_ids"], [concept["concept_id"]])
        self.assertEqual(result["still_pending_concept_ids"], [])
        self.assertFalse(self._md_path(app, concept["concept_id"]).exists())
        self.assertEqual(len(dropbox.uploads), 1)

    def test_migration_leaves_a_concept_pending_if_the_sync_still_fails(self):
        app = self.sandbox.app(DeterministicModelGateway())
        deck = app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = app.create_concept(
            deck_id=deck["deck_id"], title="Plain", markdown="Plain body.", idempotency_key="concept"
        )["concept"]
        self._legacy_promote_with_no_dropbox(app, concept)

        app.dropbox = FakeDropboxGateway(fail_all=True)
        app.dropbox_roam_folder = ROAM_FOLDER
        result = app.migrate_promoted_concepts_to_dropbox()

        self.assertEqual(result["synced_concept_ids"], [])
        self.assertEqual(result["still_pending_concept_ids"], [concept["concept_id"]])
        self.assertTrue(self._md_path(app, concept["concept_id"]).exists())
        self.assertEqual(self._pending(app, concept["concept_id"]), 1)


if __name__ == "__main__":
    unittest.main()
