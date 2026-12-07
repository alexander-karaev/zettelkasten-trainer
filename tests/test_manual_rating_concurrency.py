import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from services.trainer.application import AppError
from services.trainer.local_gateway import DeterministicModelGateway
from tests.sandbox import TestSandbox


class ManualRatingConcurrencyTests(unittest.TestCase):
    def test_simultaneous_ratings_with_different_keys_record_only_one_attempt(self):
        sandbox = TestSandbox().start()
        self.addCleanup(sandbox.cleanup)
        app = sandbox.app(DeterministicModelGateway())
        deck = app.create_deck(title="Concurrent", idempotency_key="deck")["deck"]
        app.create_concept(deck_id=deck["deck_id"], title="One", markdown="Body", idempotency_key="concept")
        app.process_generation_batches()
        session = app.start_session(deck_id=deck["deck_id"], idempotency_key="session")["session"]
        barrier = Barrier(2)
        decide = app.scheduler.decide

        def concurrent_decide(**kwargs):
            barrier.wait(timeout=5)
            return decide(**kwargs)

        def rate(index):
            try:
                app.rate_focused_presentation(session_id=session["session_id"], label="Good", idempotency_key=f"rating-{index}")
                return "saved"
            except AppError:
                return "rejected"

        with patch.object(app.scheduler, "decide", side_effect=concurrent_decide):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(rate, range(2)))
        self.assertCountEqual(results, ["saved", "rejected"])
        self.assertEqual(len(app.store.all("SELECT * FROM review_attempts")), 1)
        self.assertEqual(len(app.store.all("SELECT * FROM schedule_decisions")), 1)
        app.rebuild_projection()
        self.assertEqual(len(app.store.all("SELECT * FROM schedule_decisions")), 1)
