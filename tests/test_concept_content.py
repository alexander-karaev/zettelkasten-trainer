import unittest

from services.trainer.local_gateway import DeterministicModelGateway
from tests.sandbox import TestSandbox


class ConceptContentTests(unittest.TestCase):
    def test_create_update_and_rebuild_preserve_markdown_whitespace(self):
        sandbox = TestSandbox().start()
        self.addCleanup(sandbox.cleanup)
        app = sandbox.app(DeterministicModelGateway())
        deck = app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        markdown = "    indented code\n    second line\n\n"
        concept = app.create_concept(
            deck_id=deck["deck_id"], title="Code", markdown=markdown, idempotency_key="concept"
        )["concept"]
        self.assertEqual(concept["markdown"], markdown)
        updated = "\n    updated code\n"
        app.update_concept(concept_id=concept["concept_id"], title="Code", markdown=updated, idempotency_key="update")
        self.assertEqual(app.get_concept(concept["concept_id"])["concept"]["markdown"], updated)
        app.rebuild_projection()
        self.assertEqual(app.get_concept(concept["concept_id"])["concept"]["markdown"], updated)
