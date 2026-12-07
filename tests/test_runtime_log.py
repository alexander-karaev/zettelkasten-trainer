import json
import subprocess
import sys
import unittest
from pathlib import Path

from services.trainer.runtime_log import RuntimeLogger
from tests.sandbox import TestSandbox
from tests.test_e2e import StubModelGateway


ROOT = Path(__file__).resolve().parents[1]


class RuntimeLogTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()

    def tearDown(self):
        self.sandbox.cleanup()

    # Ensures runtime diagnostics are written as parseable JSONL records.
    def test_runtime_logger_writes_structured_jsonl(self):
        logger = RuntimeLogger(str(self.sandbox.log_dir("jsonl")))

        logger.info("test.event", deck_id="deck-1")

        records = self.records(logger.path)
        self.assertEqual(records[0]["level"], "info")
        self.assertEqual(records[0]["event"], "test.event")
        self.assertEqual(records[0]["deck_id"], "deck-1")
        self.assertIn("timestamp", records[0])

    # Ensures application mutations emit forensic operation and domain-change records.
    def test_app_mutation_logs_forensic_details(self):
        app = self.sandbox.app(StubModelGateway(), "app-logs")
        logger = app.runtime_log

        deck = app.create_deck(title="Logged Deck", idempotency_key="logged-deck")["deck"]
        concept = app.create_concept(
            deck_id=deck["deck_id"],
            title="Logged Concept",
            markdown="Sensitive body should stay out of runtime logs",
            idempotency_key="logged-concept",
        )["concept"]
        app.process_generation_batches()
        session = app.start_session(deck_id=deck["deck_id"], idempotency_key="logged-session")["session"]
        app.show_answer(session_id=session["session_id"], idempotency_key="logged-show-answer")
        app.rate_focused_presentation(
            session_id=session["session_id"],
            label="Good",
            idempotency_key="logged-rating",
        )
        app.update_concept(
            concept_id=concept["concept_id"],
            title="Logged Concept Edited",
            markdown="Edited sensitive body should stay out of runtime logs",
            idempotency_key="logged-update",
        )

        records = self.records(logger.path)
        events = [record["event"] for record in records]
        self.assertIn("operation.started", events)
        self.assertIn("operation.claimed", events)
        self.assertIn("operation.succeeded", events)
        self.assertIn("deck.created", events)
        self.assertIn("concept.created", events)
        self.assertIn("concept.initial_generation_queued", events)
        self.assertIn("generation.batch_concept_queued", events)
        self.assertIn("generation.concept.succeeded", events)
        self.assertIn("review_session.started", events)
        self.assertIn("review_session.advanced", events)
        self.assertIn("review_presentation.answer_revealed", events)
        self.assertIn("review_presentation.manual_rated", events)
        self.assertIn("concept.updated", events)
        self.assertIn("concept.active_questions_staled", events)
        serialized = "\n".join(json.dumps(record, sort_keys=True) for record in records)
        self.assertNotIn("Sensitive body", serialized)
        self.assertNotIn("Edited sensitive body", serialized)

    # Ensures the worker clear-logs command removes runtime log files from the configured folder.
    def test_clear_logs_worker_command_removes_runtime_logs(self):
        log_dir = self.sandbox.log_dir("clear-logs")
        log_dir.mkdir()
        (log_dir / "trainer.jsonl").write_text('{"event":"old"}\n', encoding="utf-8")
        env = self.sandbox.env("clear-logs")

        result = subprocess.run(
            [sys.executable, "services/worker/run_worker.py", "--clear-logs"],
            cwd=str(ROOT),
            env=env,
            text=True,
            capture_output=True,
        )

        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertEqual(list(log_dir.iterdir()), [])

    def records(self, path: Path):
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


if __name__ == "__main__":
    unittest.main()
