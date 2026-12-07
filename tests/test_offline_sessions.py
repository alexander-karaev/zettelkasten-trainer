import json
import unittest

from services.trainer.local_gateway import DeterministicModelGateway
from tests.sandbox import TestSandbox


class OfflineSessionTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()
        self.addCleanup(self.sandbox.cleanup)
        self.app = self.sandbox.app(DeterministicModelGateway())
        self.deck = self.app.create_deck(title="Offline", idempotency_key="deck")["deck"]

    def add_concepts(self, *titles):
        for title in titles:
            self.app.create_concept(
                deck_id=self.deck["deck_id"], title=title, markdown=f"Note {title}", idempotency_key=f"c-{title}"
            )
        self.app.process_generation_batches()

    def snapshot(self):
        [snapshot] = [s for s in self.app.sync_offline_sessions()["sessions"] if s["deck_id"] == self.deck["deck_id"]]
        return snapshot

    def item(self, snapshot, title):
        return next(item for item in snapshot["items"] if item["concept_title"] == title)

    def rate_offline(self, snapshot, item, label, key, based_on=None):
        return self.app.rate_offline_question(
            deck_id=self.deck["deck_id"],
            session_id=snapshot["session_id"],
            question_id=item["question_id"],
            label=label,
            idempotency_key=key,
            based_on_attempts=item["prior_attempts"] if based_on is None else based_on,
        )

    def decisions(self, item):
        return self.app.store.all("SELECT * FROM schedule_decisions WHERE concept_id = ?", (item["concept_id"],))

    def sessions(self):
        return self.app.store.all("SELECT session_id, status FROM review_sessions ORDER BY created_at")

    def test_sync_opens_a_session_only_for_decks_with_cards_due(self):
        empty = self.app.create_deck(title="Empty", idempotency_key="empty")["deck"]
        self.add_concepts("A", "B")
        snapshots = {s["deck_id"]: s for s in self.app.sync_offline_sessions()["sessions"]}
        self.assertIsNone(snapshots[empty["deck_id"]]["session_id"])
        snapshot = snapshots[self.deck["deck_id"]]
        self.assertIsNotNone(snapshot["session_id"])
        self.assertEqual([i["concept_title"] for i in snapshot["items"]], ["A", "B"])
        self.assertEqual(snapshot["queue_state"]["current"]["question_id"], snapshot["items"][0]["question_id"])
        self.assertTrue(all(i["hidden_reference_answer"] for i in snapshot["items"]))
        self.assertEqual(len(self.sessions()), 1)
        # Syncing again reuses the open session rather than opening another.
        self.assertEqual(self.snapshot()["session_id"], snapshot["session_id"])
        self.assertEqual(len(self.sessions()), 1)

    def test_snapshot_includes_questions_generated_after_the_session_started(self):
        self.add_concepts("A")
        self.snapshot()
        self.add_concepts("Late")
        self.assertEqual([i["concept_title"] for i in self.snapshot()["items"]], ["A", "Late"])

    def test_ratings_apply_out_of_order_and_leave_the_current_card_alone(self):
        self.add_concepts("A", "B", "C")
        snapshot = self.snapshot()
        result = self.rate_offline(snapshot, self.item(snapshot, "C"), "Good", "off-c")
        self.assertEqual(result["outcome"], "applied")
        self.assertEqual(len(self.decisions(self.item(snapshot, "C"))), 1)
        session = self.app.get_session(snapshot["session_id"])["session"]
        self.assertEqual(session["active_item"]["concept_title"], "A")
        self.assertEqual(session["queue_counts"]["ordinary"], 1)  # B left; C is done

        for title, key in (("A", "off-a"), ("B", "off-b")):
            self.assertEqual(self.rate_offline(snapshot, self.item(snapshot, title), "Good", key)["outcome"], "applied")
        self.assertEqual(self.app.get_session(snapshot["session_id"])["session"]["status"], "completed")

    def test_server_wins_when_the_card_was_reviewed_since_the_snapshot(self):
        self.add_concepts("A")
        snapshot = self.snapshot()
        item = self.item(snapshot, "A")
        # Reviewed online (another device, or this one) after the device took its snapshot.
        self.app.rate_focused_presentation(session_id=snapshot["session_id"], label="Hard", idempotency_key="online")
        result = self.rate_offline(snapshot, item, "Easy", "off-a")
        self.assertEqual(result, {"outcome": "superseded"})
        [decision] = self.decisions(item)
        self.assertEqual(json.loads(decision["next_state_json"])["last_rating"], 2)  # Hard, from online

    def test_again_then_good_on_the_same_card_both_apply(self):
        self.add_concepts("A", "B")
        snapshot = self.snapshot()
        item = self.item(snapshot, "A")
        self.assertEqual(self.rate_offline(snapshot, item, "Again", "off-1")["outcome"], "applied")
        # The device counts its own earlier rating, so the second is based on one more attempt.
        result = self.rate_offline(snapshot, item, "Good", "off-2", based_on=item["prior_attempts"] + 1)
        self.assertEqual(result["outcome"], "applied")
        self.assertEqual(len(self.decisions(item)), 2)

    def test_a_session_finished_elsewhere_moves_the_rating_to_the_next_session(self):
        self.add_concepts("A", "B")
        snapshot = self.snapshot()
        self.app.finish_session(session_id=snapshot["session_id"], idempotency_key="finish-elsewhere")
        result = self.rate_offline(snapshot, self.item(snapshot, "B"), "Good", "off-b")
        self.assertEqual(result["outcome"], "applied")
        self.assertNotEqual(result["session"]["session_id"], snapshot["session_id"])
        self.assertEqual(len(self.decisions(self.item(snapshot, "B"))), 1)

    def test_replaying_the_same_rating_applies_it_once(self):
        self.add_concepts("A", "B")
        snapshot = self.snapshot()
        item = self.item(snapshot, "B")
        first = self.rate_offline(snapshot, item, "Good", "off-b")
        second = self.rate_offline(snapshot, item, "Good", "off-b")
        self.assertEqual(first["outcome"], "applied")
        self.assertEqual(second["outcome"], "applied")
        self.assertEqual(len(self.decisions(item)), 1)

    def test_a_card_no_longer_in_the_session_is_dropped(self):
        self.add_concepts("A", "B")
        snapshot = self.snapshot()
        item = self.item(snapshot, "A")
        self.app.rate_focused_presentation(session_id=snapshot["session_id"], label="Good", idempotency_key="online")
        # Without a based_on count there's no conflict check, but A has left the session.
        result = self.app.rate_offline_question(
            deck_id=self.deck["deck_id"],
            session_id=snapshot["session_id"],
            question_id=item["question_id"],
            label="Easy",
            idempotency_key="legacy",
        )
        self.assertEqual(result, {"outcome": "not_due"})
        self.assertEqual(len(self.decisions(item)), 1)

    def test_out_of_order_ratings_survive_a_projection_rebuild(self):
        self.add_concepts("A", "B", "C")
        snapshot = self.snapshot()
        self.rate_offline(snapshot, self.item(snapshot, "C"), "Again", "off-c")
        self.rate_offline(snapshot, self.item(snapshot, "B"), "Good", "off-b")
        tables = ("review_sessions", "review_presentations", "review_attempts", "schedule_decisions")
        before = {t: self.app.store.all(f"SELECT * FROM {t} ORDER BY 1") for t in tables}
        self.app.rebuild_projection()
        after = {t: self.app.store.all(f"SELECT * FROM {t} ORDER BY 1") for t in tables}
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
