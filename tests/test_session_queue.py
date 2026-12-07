import unittest
from datetime import timedelta

from services.trainer.session_queue import (
    advance_to_next,
    answer_current,
    clear_current,
    current_item,
    is_complete,
    new_queue_state,
    rate_presented,
)
from services.trainer.timeutils import utc_now, utc_now_iso


class SessionQueueTests(unittest.TestCase):
    # Ensures Again retries wait for two other questions and reuse the same item.
    def test_again_reuses_same_question_after_two_other_presentations(self):
        # Use three ordinary items so one Again retry can wait behind two different questions.
        state = new_queue_state(
            [
                {"concept_id": "c1", "question_id": "q1"},
                {"concept_id": "c2", "question_id": "q2"},
                {"concept_id": "c3", "question_id": "q3"},
            ]
        )

        # First item is failed, then two other ordinary items are presented and resolved.
        item, state = advance_to_next(state)
        self.assertEqual(item["question_id"], "q1")
        state = answer_current(state, "Again")
        item, state = advance_to_next(state)
        self.assertEqual(item["question_id"], "q2")
        state = answer_current(state, "Good")
        item, state = advance_to_next(state)
        self.assertEqual(item["question_id"], "q3")
        state = answer_current(state, "Good")

        # The retry is now eligible and must be the same question marked as retry work.
        item, state = advance_to_next(state)
        self.assertEqual(item["question_id"], "q1")
        self.assertEqual(item["source"], "retry")

    # Ensures an Again retry returns immediately when no ordinary work remains.
    def test_retry_returns_immediately_when_no_ordinary_work_remains(self):
        # With a one-question queue, Again should not create an artificial waiting gap.
        state = new_queue_state([{"concept_id": "c1", "question_id": "q1"}])
        item, state = advance_to_next(state)
        state = answer_current(state, "Again")
        item, state = advance_to_next(state)
        self.assertEqual(item["question_id"], "q1")

    # Ensures elapsed time can make a queued retry eligible.
    def test_retry_becomes_eligible_after_two_minutes(self):
        # A retry older than the threshold should outrank ordinary work.
        now = utc_now()
        old = (now - timedelta(minutes=3)).isoformat().replace("+00:00", "Z")
        state = new_queue_state(
            [{"concept_id": "c2", "question_id": "q2"}],
            [{"concept_id": "c1", "question_id": "q1", "enqueued_at": old, "presented_count_at_enqueue": 0}],
        )
        item, state = advance_to_next(state, now.isoformat().replace("+00:00", "Z"))
        self.assertEqual(item["question_id"], "q1")

    # Ensures reading current and advancing are separate queue operations.
    def test_current_item_is_read_only_and_advance_requires_no_current(self):
        # Advancing selects a current item; subsequent reads should not mutate state.
        state = new_queue_state([{"concept_id": "c1", "question_id": "q1"}])
        item, state = advance_to_next(state)

        self.assertEqual(current_item(state), item)
        with self.assertRaises(ValueError):
            advance_to_next(state)

    # Ensures explicit Next can clear current without rating it.
    def test_clear_current_does_not_resolve_or_retry_item(self):
        # Opening the next question should not silently grade the previous one.
        state = new_queue_state([{"concept_id": "c1", "question_id": "q1"}])
        _, state = advance_to_next(state)

        state = clear_current(state)

        self.assertIsNone(current_item(state))
        self.assertEqual(state["reviewed_concept_ids"], [])
        self.assertEqual(state["resolved_question_ids"], [])
        self.assertEqual(state["retries"], [])

    # Ensures manual ratings can be applied to a no-longer-current presentation.
    def test_rate_presented_can_requeue_past_presentation(self):
        # A focused old chat can still be manually marked Again without changing current.
        state = new_queue_state(
            [
                {"concept_id": "c1", "question_id": "q1"},
                {"concept_id": "c2", "question_id": "q2"},
            ]
        )
        first, state = advance_to_next(state)
        state = clear_current(state)
        second, state = advance_to_next(state)

        state = rate_presented(state, first, "Again")

        self.assertEqual(current_item(state), second)
        self.assertEqual(state["retries"][0]["question_id"], "q1")

    # Ensures a session is complete only after ordinary and retry queues are empty.
    def test_complete_only_when_queues_empty(self):
        # An empty queue is complete; any ordinary work keeps the session open.
        state = new_queue_state([])
        self.assertTrue(is_complete(state))
        state = new_queue_state([{"concept_id": "c1", "question_id": "q1"}])
        self.assertFalse(is_complete(state))


if __name__ == "__main__":
    unittest.main()
