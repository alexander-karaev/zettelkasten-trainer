import unittest

from services.trainer.local_gateway import DeterministicModelGateway
from tests.sandbox import TestSandbox


class DeckDueCountTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()
        self.addCleanup(self.sandbox.cleanup)
        self.app = self.sandbox.app(DeterministicModelGateway())
        self.deck = self.app.create_deck(title="Due", idempotency_key="deck")["deck"]

    def add_concepts(self, *titles):
        for title in titles:
            self.app.create_concept(
                deck_id=self.deck["deck_id"], title=title, markdown=f"Note {title}", idempotency_key=f"c-{title}"
            )
        self.app.process_generation_batches()

    def due(self):
        [deck] = [d for d in self.app.list_decks()["decks"] if d["deck_id"] == self.deck["deck_id"]]
        return deck["due_count"]

    def start(self, key="start"):
        return self.app.start_session(deck_id=self.deck["deck_id"], idempotency_key=key)["session"]

    def rate(self, session, label, key):
        return self.app.rate_focused_presentation(session_id=session["session_id"], label=label, idempotency_key=key)

    def test_concept_without_a_question_yet_is_not_due(self):
        self.app.create_concept(deck_id=self.deck["deck_id"], title="A", markdown="Note", idempotency_key="c")
        self.assertEqual(self.due(), 0)

    def test_new_questions_are_due_before_any_session(self):
        self.add_concepts("A", "B")
        self.assertEqual(self.due(), 2)

    def test_active_session_counts_what_is_left_in_it(self):
        self.add_concepts("A", "B", "C")
        session = self.start()
        self.assertEqual(self.due(), 3)  # the shown card is still outstanding
        self.rate(session, "Good", "r1")
        self.assertEqual(self.due(), 2)

    def test_again_keeps_the_card_due_in_the_session(self):
        self.add_concepts("A")
        session = self.start()
        self.rate(session, "Again", "r1")
        self.assertEqual(self.due(), 1)

    def test_a_question_generated_mid_session_counts(self):
        self.add_concepts("A", "B")
        self.start()
        self.add_concepts("Late")
        self.assertEqual(self.due(), 3)

    def test_nothing_due_once_everything_is_reviewed(self):
        self.add_concepts("A")
        session = self.start()
        self.rate(session, "Good", "r1")
        self.assertEqual(self.due(), 0)

    def test_counting_does_not_change_the_session(self):
        self.add_concepts("A")
        session = self.start()
        self.add_concepts("Late")
        before = self.app.store.one("SELECT queue_state_json FROM review_sessions WHERE session_id = ?", (session["session_id"],))
        self.due()
        after = self.app.store.one("SELECT queue_state_json FROM review_sessions WHERE session_id = ?", (session["session_id"],))
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
