import unittest

from services.trainer.local_gateway import DeterministicModelGateway
from tests.sandbox import TestSandbox


class IdempotencyRebuildTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()
        self.addCleanup(self.sandbox.cleanup)
        self.app = self.sandbox.app(DeterministicModelGateway())

    def test_succeeded_key_survives_rebuild_and_replay_returns_the_cached_response(self):
        original = self.app.create_deck(title="Notes", idempotency_key="deck-key")

        self.app.rebuild_projection()

        replayed = self.app.create_deck(title="A different title entirely", idempotency_key="deck-key")
        self.assertEqual(replayed, original)
        self.assertEqual(len(self.app.store.all("SELECT * FROM decks")), 1)

    def test_a_fresh_key_still_works_normally_after_a_rebuild(self):
        self.app.create_deck(title="Notes", idempotency_key="deck-key")
        self.app.rebuild_projection()

        self.app.create_deck(title="Another deck", idempotency_key="another-deck-key")

        self.assertEqual(len(self.app.store.all("SELECT * FROM decks")), 2)


if __name__ == "__main__":
    unittest.main()
