import unittest

from services.trainer.local_gateway import DeterministicModelGateway
from services.trainer.projector import ProjectionError
from tests.sandbox import TestSandbox

NODE_A = (
    ":PROPERTIES:\n:ID:       node-a\n:END:\n"
    "#+title: Node A\n\nBody of node A, linking to [[id:node-b][Node B]].\n"
)
NODE_B = (
    ":PROPERTIES:\n:ID:       node-b\n:END:\n"
    "#+title: Node B\n\nBody of node B, linking to [[id:node-c][Node C]].\n"
)
NODE_C = ":PROPERTIES:\n:ID:       node-c\n:END:\n#+title: Node C\n\nBody of node C.\n"
PLAIN_ORG = "#+title: Just a plain note\n\nNo roam id here.\n"


class RoamSyncTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()
        self.addCleanup(self.sandbox.cleanup)
        self.app = self.sandbox.app(DeterministicModelGateway())

    def test_a_file_with_no_id_is_not_indexed(self):
        result = self.app.sync_roam_nodes(nodes=[{"path": "notes/plain.org", "content": PLAIN_ORG}], idempotency_key="k1")
        self.assertEqual(result["indexed_node_ids"], [])
        self.assertEqual(self.app.store.all("SELECT * FROM roam_nodes"), [])

    def test_a_new_roam_node_is_indexed_with_no_affected_concepts(self):
        result = self.app.sync_roam_nodes(
            nodes=[{"path": "roam/a.org", "content": NODE_A}, {"path": "roam/b.org", "content": NODE_B}],
            idempotency_key="k1",
        )
        self.assertEqual(sorted(result["indexed_node_ids"]), ["node-a", "node-b"])
        self.assertEqual(result["affected_concept_ids"], [])
        rows = self.app.store.all("SELECT node_id, title FROM roam_nodes ORDER BY node_id")
        self.assertEqual(rows, [{"node_id": "node-a", "title": "Node A"}, {"node_id": "node-b", "title": "Node B"}])
        # node-b's own content links onward to node-c -- that edge is recorded even though node-c
        # itself was never synced in this test (links have no FK on their target, see schema.sql).
        links = self.app.store.all("SELECT * FROM roam_links ORDER BY from_node_id")
        self.assertEqual(
            links,
            [
                {"from_node_id": "node-a", "to_node_id": "node-b"},
                {"from_node_id": "node-b", "to_node_id": "node-c"},
            ],
        )

    def test_resyncing_unchanged_content_is_a_no_op(self):
        self.app.sync_roam_nodes(nodes=[{"path": "roam/a.org", "content": NODE_A}], idempotency_key="k1")
        result = self.app.sync_roam_nodes(nodes=[{"path": "roam/a.org", "content": NODE_A}], idempotency_key="k2")
        self.assertEqual(result["indexed_node_ids"], [])

    def test_creating_a_concept_from_a_roam_file_records_the_dependency(self):
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = self.app.create_concept(
            deck_id=deck["deck_id"], title="Node A", markdown=NODE_A, idempotency_key="concept"
        )["concept"]
        self.assertEqual(concept["roam_node_id"], "node-a")
        deps = self.app.store.all("SELECT * FROM concept_roam_dependencies WHERE concept_id = ?", (concept["concept_id"],))
        self.assertEqual(deps, [{"concept_id": concept["concept_id"], "roam_node_id": "node-a"}])

    def test_a_substantive_change_to_a_dependency_stales_and_regenerates_the_question(self):
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = self.app.create_concept(
            deck_id=deck["deck_id"], title="Node A", markdown=NODE_A, idempotency_key="concept"
        )["concept"]
        self.app.sync_roam_nodes(nodes=[{"path": "roam/a.org", "content": NODE_A}], idempotency_key="sync1")
        self.app.process_generation_batches()
        original_question = self.app.get_concept(concept["concept_id"])["active_question"]
        self.assertIsNotNone(original_question)

        changed = NODE_A.replace("Body of node A", "Substantively different body of node A")
        result = self.app.sync_roam_nodes(nodes=[{"path": "roam/a.org", "content": changed}], idempotency_key="sync2")
        self.assertEqual(result["affected_concept_ids"], [concept["concept_id"]])
        self.assertIsNone(self.app.get_concept(concept["concept_id"])["active_question"])

        self.app.process_generation_batches()
        replacement_question = self.app.get_concept(concept["concept_id"])["active_question"]
        self.assertIsNotNone(replacement_question)
        self.assertNotEqual(replacement_question["question_id"], original_question["question_id"])

    def test_a_substantive_change_to_a_concepts_own_node_updates_its_markdown_and_title(self):
        # concepts.markdown previously never refreshed from the real file at all (see
        # ARCHITECTURE.md's "Known gap" note this closes) -- only roam_nodes.markdown did.
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = self.app.create_concept(
            deck_id=deck["deck_id"], title="Node A", markdown=NODE_A, idempotency_key="concept"
        )["concept"]
        self.app.sync_roam_nodes(nodes=[{"path": "roam/a.org", "content": NODE_A}], idempotency_key="sync1")

        changed = NODE_A.replace("Body of node A", "Substantively different body of node A").replace(
            "#+title: Node A", "#+title: Node A, Renamed"
        )
        self.app.sync_roam_nodes(nodes=[{"path": "roam/a.org", "content": changed}], idempotency_key="sync2")

        reloaded = self.app.get_concept(concept["concept_id"])["concept"]
        self.assertEqual(reloaded["markdown"], changed)
        self.assertEqual(reloaded["title"], "Node A, Renamed")

        # Event-sourced, not just a live DB write -- a rebuild must reflect the same content rather
        # than reverting to what concept_created originally carried. (The rebuild itself still
        # raises ProjectionError per the unrelated roam-dependency gate, since roam_nodes
        # isn't event-sourced -- events already applied by the time that gate fires, confirmed next.)
        with self.assertRaises(ProjectionError):
            self.app.rebuild_projection()
        rebuilt = self.app.get_concept(concept["concept_id"])["concept"]
        self.assertEqual(rebuilt["markdown"], changed)
        self.assertEqual(rebuilt["title"], "Node A, Renamed")

    def test_a_cosmetic_change_does_not_stale_the_question(self):
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = self.app.create_concept(
            deck_id=deck["deck_id"], title="Node A", markdown=NODE_A, idempotency_key="concept"
        )["concept"]
        self.app.sync_roam_nodes(nodes=[{"path": "roam/a.org", "content": NODE_A}], idempotency_key="sync1")
        self.app.process_generation_batches()
        original_question = self.app.get_concept(concept["concept_id"])["active_question"]

        # The stub gateway's roam_impact_check reads "cosmetic" out of the change summary it's
        # given; the summary is built from the node's own content, so putting that word in the
        # new content is how a test (without a real model) drives a "not affected" verdict.
        changed = NODE_A.replace("Body of node A", "Cosmetic fix to node A")
        result = self.app.sync_roam_nodes(nodes=[{"path": "roam/a.org", "content": changed}], idempotency_key="sync2")
        self.assertEqual(result["affected_concept_ids"], [])
        self.assertEqual(
            self.app.get_concept(concept["concept_id"])["active_question"]["question_id"],
            original_question["question_id"],
        )

    def test_unconverted_roam_nodes_excludes_ones_already_linked_to_a_concept(self):
        self.app.sync_roam_nodes(
            nodes=[{"path": "roam/a.org", "content": NODE_A}, {"path": "roam/b.org", "content": NODE_B}],
            idempotency_key="k1",
        )
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        self.app.create_concept(deck_id=deck["deck_id"], title="Node A", markdown=NODE_A, idempotency_key="concept")

        unconverted = {row["node_id"] for row in self.app.list_unconverted_roam_nodes()["roam_nodes"]}
        self.assertEqual(unconverted, {"node-b"})

    def test_assigning_a_deck_to_an_unconverted_roam_node_creates_a_concept_with_no_duplicate_file(self):
        self.app.sync_roam_nodes(nodes=[{"path": "roam/a.org", "content": NODE_A}], idempotency_key="k1")
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]

        result = self.app.create_concept_from_roam_node(
            node_id="node-a", deck_id=deck["deck_id"], idempotency_key="convert1"
        )
        concept = result["concept"]
        self.assertEqual(concept["deck_id"], deck["deck_id"])
        self.assertEqual(concept["roam_node_id"], "node-a")
        self.assertEqual(concept["title"], "Node A")
        self.assertEqual(concept["markdown"], NODE_A)
        # No concepts/<id>.md written -- the real .org file is the only copy.
        md_path = self.app.git_writer.repo_path / "concepts" / f"{concept['concept_id']}.md"
        self.assertFalse(md_path.exists())

        self.assertEqual(self.app.list_unconverted_roam_nodes()["roam_nodes"], [])
        self.app.process_generation_batches()
        self.assertIsNotNone(self.app.get_concept(concept["concept_id"])["active_question"])

    def test_assigning_a_deck_to_an_already_converted_node_just_reassigns_it(self):
        self.app.sync_roam_nodes(nodes=[{"path": "roam/a.org", "content": NODE_A}], idempotency_key="k1")
        deck_one = self.app.create_deck(title="Deck One", idempotency_key="deck1")["deck"]
        deck_two = self.app.create_deck(title="Deck Two", idempotency_key="deck2")["deck"]
        first = self.app.create_concept_from_roam_node(
            node_id="node-a", deck_id=deck_one["deck_id"], idempotency_key="convert1"
        )["concept"]

        result = self.app.create_concept_from_roam_node(
            node_id="node-a", deck_id=deck_two["deck_id"], idempotency_key="convert2"
        )
        self.assertEqual(result["concept"]["concept_id"], first["concept_id"])
        self.assertEqual(result["concept"]["deck_id"], deck_two["deck_id"])
        self.assertEqual(self.app.store.all("SELECT concept_id FROM concepts WHERE roam_node_id = 'node-a'"), [
            {"concept_id": first["concept_id"]}
        ])

    def test_get_roam_node_returns_full_content(self):
        self.app.sync_roam_nodes(nodes=[{"path": "roam/a.org", "content": NODE_A}], idempotency_key="k1")
        node = self.app.get_roam_node("node-a")["node"]
        self.assertEqual(node["title"], "Node A")
        self.assertEqual(node["markdown"], NODE_A)

    def test_get_roam_node_graph_expands_with_radius(self):
        self.app.sync_roam_nodes(
            nodes=[
                {"path": "roam/a.org", "content": NODE_A},
                {"path": "roam/b.org", "content": NODE_B},
                {"path": "roam/c.org", "content": NODE_C},
            ],
            idempotency_key="k1",
        )
        one_hop = self.app.get_roam_node_graph("node-a", radius=1)
        self.assertEqual({n["node_id"] for n in one_hop["nodes"]}, {"node-a", "node-b"})
        self.assertEqual(one_hop["edges"], [{"from": "node-a", "to": "node-b"}])

        two_hop = self.app.get_roam_node_graph("node-a", radius=2)
        self.assertEqual({n["node_id"] for n in two_hop["nodes"]}, {"node-a", "node-b", "node-c"})
        self.assertEqual(
            sorted((e["from"], e["to"]) for e in two_hop["edges"]),
            [("node-a", "node-b"), ("node-b", "node-c")],
        )


if __name__ == "__main__":
    unittest.main()
