import unittest
from datetime import timedelta
from unittest.mock import patch

from services.trainer.local_gateway import DeterministicModelGateway
from services.trainer.timeutils import parse_utc
from tests.sandbox import TestSandbox


class SchedulerIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()
        self.addCleanup(self.sandbox.cleanup)
        self.app = self.sandbox.app(DeterministicModelGateway())
        self.deck = self.app.create_deck(title="Due tests", idempotency_key="deck")["deck"]
        self.concept = self.app.create_concept(
            deck_id=self.deck["deck_id"], title="Recall", markdown="A note", idempotency_key="concept"
        )["concept"]
        self.app.process_generation_batches()
        self.session = self.app.start_session(deck_id=self.deck["deck_id"], idempotency_key="session")["session"]

    def review_and_generate(self):
        self.app.rate_focused_presentation(session_id=self.session["session_id"], label="Good", idempotency_key="good")
        self.app.finish_session(session_id=self.session["session_id"], idempotency_key="finish")
        self.app.process_generation_batches()
        return self.app._latest_schedule_state(self.concept["concept_id"])["next_due_at"]

    def test_future_due_excluded_then_admitted_at_exact_boundary_on_next_start(self):
        due = self.review_and_generate()
        before = (parse_utc(due) - timedelta(microseconds=1)).isoformat().replace("+00:00", "Z")
        with patch("services.trainer.app.clock.now", return_value=before):
            session = self.app.start_session(deck_id=self.deck["deck_id"], idempotency_key="before-due")["session"]
            self.assertIsNone(session["active_item"])
            self.assertEqual(session["queue_counts"]["ordinary"], 0)
            # Nothing due yet: the session ends at once.
            self.assertEqual(session["status"], "completed")
        with patch("services.trainer.app.clock.now", return_value=due):
            ready = self.app.start_session(deck_id=self.deck["deck_id"], idempotency_key="at-due")["session"]
            self.assertNotEqual(ready["session_id"], session["session_id"])
            self.assertEqual(ready["active_item"]["concept_id"], self.concept["concept_id"])
            self.assertEqual(ready["active_item"]["source"], "ordinary")

    def test_due_filter_survives_projection_rebuild_and_fresh_session(self):
        due = self.review_and_generate()
        self.app.rebuild_projection()
        with patch("services.trainer.app.clock.now", return_value=due):
            session = self.app.start_session(deck_id=self.deck["deck_id"], idempotency_key="at-due")["session"]
        self.assertEqual(session["active_item"]["concept_id"], self.concept["concept_id"])
        self.assertEqual(self.app._latest_schedule_state(self.concept["concept_id"])["next_due_at"], due)

    def test_again_retry_remains_available_before_persistent_due_time(self):
        self.app.rate_focused_presentation(session_id=self.session["session_id"], label="Again", idempotency_key="again")
        self.app.finish_session(session_id=self.session["session_id"], idempotency_key="finish")
        memory = self.app._latest_schedule_state(self.concept["concept_id"])
        with patch("services.trainer.app.clock.now", return_value=memory["last_review"]):
            resumed = self.app.start_session(deck_id=self.deck["deck_id"], idempotency_key="resume")["session"]
        self.assertEqual(resumed["active_item"]["source"], "retry")
        self.assertEqual(resumed["active_item"]["concept_id"], self.concept["concept_id"])

    def test_next_after_stop_does_not_mutate_presentations_or_queue(self):
        stopped = self.app.finish_session(session_id=self.session["session_id"], idempotency_key="finish")["session"]
        before = self.app.store.all("SELECT * FROM review_presentations")
        repeated = self.app.advance_session(session_id=self.session["session_id"], idempotency_key="next-after-stop")["session"]
        self.assertEqual(repeated, stopped)
        self.assertEqual(self.app.store.all("SELECT * FROM review_presentations"), before)

    def test_equal_review_timestamps_preserve_every_attempt_in_order(self):
        from services.trainer.timeutils import utc_now_iso

        with patch("services.trainer.app.clock.now", return_value=utc_now_iso()):
            for index in range(3):
                self.app.rate_focused_presentation(
                    session_id=self.session["session_id"], label="Again", idempotency_key=f"again-{index}"
                )
        memory = self.app._latest_schedule_state(self.concept["concept_id"])
        self.assertEqual(memory["reps"], 3)
        self.assertEqual(memory["lapses"], 3)
        self.app.rebuild_projection()
        self.assertEqual(self.app._latest_schedule_state(self.concept["concept_id"]), memory)
