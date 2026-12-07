import threading
import time
import unittest

from services.trainer.local_gateway import DeterministicModelGateway
from services.trainer.service_health import GRADING
from tests.sandbox import TestSandbox


class ScriptedEvaluator(DeterministicModelGateway):
    """The deterministic gateway, except the evaluator can be told to fail, call the chat
    ungradeable, or wait for the test before answering."""

    def __init__(self):
        super().__init__()
        self.mode = "normal"
        self.release = threading.Event()

    def generate_structured(self, *, role, **kwargs):
        if role == "evaluator":
            if self.mode == "fail":
                raise RuntimeError("Anthropic evaluator response omitted required field(s) after 3 attempts")
            if self.mode == "wait":
                self.release.wait(10)
            if self.mode == "ungraded":
                result = super().generate_structured(role=role, **kwargs)
                result.pop("scheduling_signal", None)
                return {**result, "verdict": "ungraded", "ungraded_reason": "Too thin to judge."}
        return super().generate_structured(role=role, **kwargs)


class BackgroundGradingTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()
        self.addCleanup(self.sandbox.cleanup)
        self.gateway = ScriptedEvaluator()
        self.app = self.sandbox.app(self.gateway)
        self.deck = self.app.create_deck(title="Deck", idempotency_key="deck")["deck"]
        for title in ("Chatted", "Untouched"):
            self.app.create_concept(
                deck_id=self.deck["deck_id"], title=title, markdown=f"Note {title}", idempotency_key=f"c-{title}"
            )
        self.app.process_generation_batches()
        self.session = self.app.start_session(deck_id=self.deck["deck_id"], idempotency_key="start")["session"]
        # Chat about the first card only, then finish; the second card is never touched.
        list(self.app.tutor_stream(session_id=self.session["session_id"], message="my answer", idempotency_key="chat"))

    def due(self):
        [deck] = [d for d in self.app.list_decks()["decks"] if d["deck_id"] == self.deck["deck_id"]]
        return deck["due_count"]

    def finish(self):
        return self.app.finish_session(session_id=self.session["session_id"], idempotency_key="finish")

    def assessed_titles(self):
        rows = self.app.store.all(
            "SELECT c.title FROM assessments a JOIN concepts c ON c.concept_id = a.concept_id ORDER BY c.title"
        )
        return [row["title"] for row in rows]

    def grading_problem(self):
        return [p for p in self.app.health()["service_problems"] if p["service"] == GRADING]

    def grading(self):
        return self.app.get_session(self.session["session_id"])["session"]["grading"]

    def test_finish_closes_the_session_and_grades_the_chat(self):
        result = self.finish()
        self.assertEqual(result["session"]["status"], "completed")
        self.assertEqual(result["grading_concept_count"], 1)
        self.assertEqual(self.assessed_titles(), ["Chatted"])
        self.assertEqual(self.due(), 1)  # the graded concept is rescheduled; the untouched one stays due
        self.assertEqual(self.grading_problem(), [])
        self.assertEqual(self.grading(), {"pending": 0, "graded": 1, "ungraded": 0})

    def test_a_chat_too_thin_to_grade_leaves_the_concept_due(self):
        self.gateway.mode = "ungraded"
        self.finish()
        self.assertEqual(self.assessed_titles(), [])
        self.assertEqual(self.due(), 2)
        self.assertEqual(self.grading_problem(), [])
        self.assertEqual(self.grading(), {"pending": 0, "graded": 0, "ungraded": 1})

    def test_every_chat_too_thin_to_grade_is_counted(self):
        # Chat about the second card too, so the session has two concepts to grade.
        sid = self.session["session_id"]
        self.app.advance_session(session_id=sid, idempotency_key="next")
        list(self.app.tutor_stream(session_id=sid, message="half an answer", idempotency_key="chat-2"))
        self.gateway.mode = "ungraded"
        self.assertEqual(self.finish()["grading_concept_count"], 2)
        self.assertEqual(self.grading(), {"pending": 0, "graded": 0, "ungraded": 2})
        self.assertEqual(self.due(), 2)

    def test_failed_grading_blocks_until_a_retry_succeeds(self):
        self.gateway.mode = "fail"
        self.assertEqual(self.finish()["session"]["status"], "completed")
        [problem] = self.grading_problem()
        self.assertIn("Chatted", problem["error"])
        self.assertEqual(self.grading(), {"pending": 1, "graded": 0, "ungraded": 0})
        self.assertEqual(self.due(), 1)  # awaiting a grade: neither due nor rescheduled
        self.app.evaluate_and_generate()  # the worker retries too, and still fails
        self.assertEqual(len(self.grading_problem()), 1)

        self.gateway.mode = "normal"
        health = self.app.recheck_services()  # the Retry button
        self.assertEqual([p for p in health["service_problems"] if p["service"] == GRADING], [])
        self.assertEqual(self.assessed_titles(), ["Chatted"])
        self.assertEqual(self.due(), 1)

    def test_a_concept_awaiting_its_grade_is_not_put_into_a_new_session(self):
        self.gateway.mode = "fail"
        self.finish()
        session = self.app.start_session(deck_id=self.deck["deck_id"], idempotency_key="start-2")["session"]
        row = self.app.store.one(
            "SELECT queue_state_json FROM review_sessions WHERE session_id = ?", (session["session_id"],)
        )
        concept_ids = {c["concept_id"]: c["title"] for c in self.app.store.all("SELECT concept_id, title FROM concepts")}
        queued = [title for concept_id, title in concept_ids.items() if concept_id in row["queue_state_json"]]
        self.assertEqual(queued, ["Untouched"])

    def test_finish_returns_before_background_grading_completes(self):
        self.app.grade_in_background = True
        self.gateway.mode = "wait"
        started = time.monotonic()
        self.assertEqual(self.finish()["session"]["status"], "completed")
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(self.assessed_titles(), [])
        self.assertEqual(self.due(), 1)
        # A worker run meanwhile skips: the background thread holds the grading lock.
        self.assertTrue(self.app.grade_finished_sessions().get("busy"))
        self.gateway.release.set()
        # Wait for the background run to let go of the lock, i.e. to have finished writing.
        deadline = time.monotonic() + 10
        while self.app.grade_finished_sessions().get("busy") and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.assessed_titles(), ["Chatted"])

    def test_grades_survive_a_rebuild(self):
        self.finish()
        before = self.due()
        self.app.rebuild_projection()
        self.assertEqual(self.assessed_titles(), ["Chatted"])
        self.assertEqual(self.due(), before)
        self.assertEqual(self.grading(), {"pending": 0, "graded": 1, "ungraded": 0})

    def test_ungraded_counts_survive_a_rebuild(self):
        self.gateway.mode = "ungraded"
        self.finish()
        self.app.rebuild_projection()
        self.assertEqual(self.grading(), {"pending": 0, "graded": 0, "ungraded": 1})
        self.assertEqual(self.due(), 2)


if __name__ == "__main__":
    unittest.main()
