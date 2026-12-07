import copy
import json
import os
import unittest
from datetime import timedelta
from unittest.mock import patch

from fsrs import State

from services.trainer.contracts import ContractError, RATING_LABELS, SCHEDULING_CONTRACT
from services.trainer.scheduler import Scheduler, is_due
from services.trainer.timeutils import parse_utc


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "TRAINER_SCHEDULER_DESIRED_RETENTION": "0.9",
            "TRAINER_SCHEDULER_ENABLE_FUZZ": "false",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.scheduler = Scheduler()

    def decide(self, rating=3, state=None, at="2026-09-07T08:00:00Z", **extra):
        assessment = {
            "assessment_id": "assessment-1", "concept_id": "concept-1", "assessed_at": at,
            "scheduling_signal": {
                "contract": SCHEDULING_CONTRACT, "rating": rating,
                "label": RATING_LABELS.get(rating, "Good"),
            }, **extra,
        }
        return self.scheduler.decide(assessment=assessment, previous_state=state or {}, decision_id="decision-1")

    def test_cold_start_all_grades_have_durable_intervals(self):
        intervals = []
        for rating in range(1, 5):
            with self.subTest(rating=rating):
                decision = self.decide(rating)
                state = decision["next_state"]
                self.assertEqual(state["state"], State.Review.value)
                self.assertIsNone(state["step"])
                self.assertEqual(state["reps"], 1)
                self.assertEqual(state["lapses"], int(rating == 1))
                self.assertGreater(state["stability"], 0)
                self.assertTrue(1 <= state["difficulty"] <= 10)
                self.assertEqual(decision["next_due_at"], state["due"])
                self.assertEqual(state["next_due_at"], state["due"])
                self.assertTrue(state["due"].endswith("Z"))
                interval = parse_utc(state["due"]) - parse_utc(decision["decided_at"])
                self.assertGreaterEqual(interval, timedelta(days=1))
                intervals.append(interval)
        self.assertEqual(intervals, sorted(intervals))

    def test_again_retries_reduce_stability_and_count_each_attempt(self):
        state = self.decide(4)["next_state"]
        for index in range(1, 4):
            previous = state
            state = self.decide(1, state, f"2026-09-07T08:0{index}:00Z")["next_state"]
            self.assertLess(state["stability"], previous["stability"])
            self.assertEqual(state["lapses"], index)
            self.assertEqual(state["reps"], index + 1)

    def test_successful_due_reviews_increase_intervals(self):
        for rating in (3, 4):
            state = self.decide(rating)["next_state"]
            interval = parse_utc(state["due"]) - parse_utc(state["last_review"])
            for _ in range(3):
                state = self.decide(rating, state, state["due"])["next_state"]
                next_interval = parse_utc(state["due"]) - parse_utc(state["last_review"])
                self.assertGreater(next_interval, interval)
                interval = next_interval

    def test_replay_is_identical_after_json_round_trip(self):
        def replay():
            state = {}
            decisions = []
            for index, rating in enumerate((1, 1, 3, 2, 4)):
                original = copy.deepcopy(state)
                decision = self.decide(rating, state, f"2026-09-{7 + index:02d}T08:00:00Z")
                self.assertEqual(state, original)
                decisions.append(decision)
                state = json.loads(json.dumps(decision["next_state"]))
            return decisions
        self.assertEqual(replay(), replay())

    def test_subject_matter_does_not_change_decision(self):
        self.assertEqual(self.decide(), self.decide(diagnosis={"gaps": ["anything"]}, answer="unrelated"))

    def test_invalid_ratings_are_rejected(self):
        for rating in (0, 5, True, 3.0, "3", None):
            with self.subTest(rating=rating), self.assertRaises(ContractError):
                self.decide(rating)

    def test_malformed_state_is_rejected(self):
        state = self.decide()["next_state"]
        for change in ({"stability": -1}, {"difficulty": 11}, {"stability": float("nan")},
                       {"lapses": -1}, {"reps": 1.5}, {"state": 99}, {"step": 0},
                       {"scheduler": "unknown"}, {"due": "2026-09-08T00:00:00Z"},
                       {"last_review": "2026-09-07T08:00:00"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.decide(state={**state, **change})
        with self.assertRaises(ValueError):
            self.decide(state={"scheduler": "py-fsrs"})
        with self.assertRaises(ValueError):
            self.decide(state=state, at="2026-09-06T08:00:00Z")

    def test_legacy_stub_state_initializes_real_memory(self):
        legacy = {"scheduler": "stub-fsrs-compatible", "stability": 100, "lapses": 2,
                  "next_due_at": "2026-09-07T08:00:00Z"}
        decision = self.decide(state=legacy)
        self.assertEqual(decision["previous_state"], legacy)
        self.assertEqual(decision["next_state"]["stability"], self.decide()["next_state"]["stability"])
        self.assertEqual(decision["next_state"]["lapses"], 2)

    def test_timezone_normalization_and_due_boundaries(self):
        self.assertEqual(self.decide(), self.decide(at="2026-09-07T10:00:00+02:00"))
        state = {"next_due_at": "2026-09-07T08:00:00Z"}
        self.assertTrue(is_due({}))
        self.assertFalse(is_due(state, "2026-09-07T07:59:59Z"))
        self.assertTrue(is_due(state, "2026-09-07T08:00:00Z"))
        self.assertTrue(is_due(state, "2026-09-07T08:00:01Z"))

    def test_configuration_is_versioned_and_retention_changes_interval(self):
        self.assertEqual(self.scheduler.config_revision, Scheduler().config_revision)
        default = self.decide(4)
        with patch.dict(os.environ, {"TRAINER_SCHEDULER_DESIRED_RETENTION": "0.95"}):
            self.scheduler = Scheduler()
        changed = self.decide(4)
        self.assertNotEqual(default["scheduler_config_revision"], changed["scheduler_config_revision"])
        self.assertLess(changed["next_due_at"], default["next_due_at"])
        config = changed["next_state"]["scheduler_config"]
        self.assertEqual(config["version"], "5.1.3")
        self.assertEqual(len(config["parameters"]), 19)
        self.assertEqual(config["learning_steps"], [])
        self.assertEqual(config["relearning_steps"], [])
        self.assertFalse(config["enable_fuzzing"])

    def test_invalid_configuration_is_rejected(self):
        for retention in ("0", "1", "nan", "inf", "invalid"):
            with patch.dict(os.environ, {"TRAINER_SCHEDULER_DESIRED_RETENTION": retention}):
                with self.assertRaises(ValueError):
                    Scheduler()
        for fuzz in ("true", "1", "invalid"):
            with patch.dict(os.environ, {"TRAINER_SCHEDULER_ENABLE_FUZZ": fuzz}):
                with self.assertRaises(ValueError):
                    Scheduler()
