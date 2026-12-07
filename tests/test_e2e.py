import base64
import hashlib
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Condition, Event
from unittest.mock import patch
from typing import Dict, Iterable, List, Optional

from services.trainer.application import (
    AppError,
    IDEMPOTENCY_NAMESPACE,
    INITIAL_GENERATION_BATCH_ID,
    REPLACEMENT_GENERATION_BATCH_ID,
    TrainerApp,
)
from services.trainer.contracts import RATING_LABELS, SCHEDULING_CONTRACT
from services.trainer.local_gateway import DeterministicModelGateway
from services.trainer.model_gateway import ModelGateway
from services.trainer.storage import dumps, loads
from tests.sandbox import TestSandbox


class StubModelGateway(ModelGateway):
    provider = "stub-local"
    model = "deterministic-stub-v1"

    def generate_structured(
        self,
        *,
        role: str,
        messages: List[Dict[str, str]],
        output_schema: str,
        policy: Dict[str, str],
        idempotency_key: str,
        attachments: Optional[List[Dict[str, str]]] = None,
    ) -> Dict:
        if role == "evaluator":
            return self._evaluate(messages, idempotency_key)
        if role == "question_generator":
            return self._generate_question(messages, idempotency_key)
        raise ValueError(f"Unsupported structured role: {role}")

    def stream_text(
        self,
        *,
        role: str,
        messages: List[Dict[str, str]],
        policy: Dict[str, str],
        idempotency_key: str,
        attachments: Optional[List[Dict[str, str]]] = None,
    ) -> Iterable[Dict[str, str]]:
        if role != "tutor":
            raise ValueError(f"Unsupported streaming role: {role}")
        text = "Stub tutor: focus on the core idea, then answer in your own words."
        for chunk in ["Stub tutor: ", "focus on the core idea, ", "then answer in your own words."]:
            yield {"type": "text_delta", "text": chunk}
        yield {
            "type": "message_completed",
            "text": text,
            "provenance": self._provenance(idempotency_key, text),
        }

    def _evaluate(self, messages: List[Dict[str, str]], idempotency_key: str) -> Dict:
        last_answer = _message_value(messages, "last_presentation_answer").strip()
        if not last_answer:
            return {
                "verdict": "ungraded",
                "ungraded_reason": "The reply to the last presentation was empty.",
                "user_feedback_markdown": "Deterministic stub assessment: ungraded (no reply to the last presentation).",
                "diagnosis": {"demonstrated": [], "gaps": [], "next_focus": "answer the question before finishing"},
                "confidence": 1.0,
                "provenance": self._provenance(idempotency_key, last_answer),
            }
        answer = _message_value(messages, "answer").lower()
        if "again" in answer or "wrong" in answer:
            rating = 1
        elif "hard" in answer:
            rating = 2
        elif "easy" in answer:
            rating = 4
        else:
            rating = 3
        label = RATING_LABELS[rating]
        return {
            "verdict": "graded",
            "user_feedback_markdown": f"Deterministic stub assessment: `{label}`.",
            "diagnosis": {
                "demonstrated": ["submitted an explicit answer"],
                "gaps": [] if rating != 1 else ["answer did not demonstrate recall"],
                "next_focus": "stay close to the original concept basis" if rating == 1 else "vary the next prompt slightly",
            },
            "confidence": 1.0,
            "scheduling_signal": {
                "contract": SCHEDULING_CONTRACT,
                "rating": rating,
                "label": label,
            },
            "provenance": self._provenance(idempotency_key, answer),
        }

    def _generate_question(self, messages: List[Dict[str, str]], idempotency_key: str) -> Dict:
        title = _message_value(messages, "concept_title") or "this concept"
        body = _message_value(messages, "concept_markdown") or title
        digest = hashlib.sha256(f"{idempotency_key}:{body}".encode("utf-8")).hexdigest()[:8]
        return {
            "user_question_markdown": f"Explain `{title}` in your own words. Stub variant {digest}.",
            "hidden_reference_answer": f"A correct answer should explain the key idea from: {body[:240]}",
            "hidden_rubric": "Again: no recall. Hard: partial. Good: correct. Easy: correct with transfer.",
            "tested_aspect": "core meaning",
            "variation_type": "direct",
            "provenance": self._provenance(idempotency_key, body),
        }

    def _provenance(self, idempotency_key: str, content: str) -> Dict[str, str]:
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        return {
            "provider": self.provider,
            "model": self.model,
            "prompt_revision": "stub-prompts/v1",
            "request_hash": f"sha256:{hashlib.sha256(idempotency_key.encode('utf-8')).hexdigest()}",
            "response_hash": f"sha256:{digest}",
        }


class FailingOnceEvaluatorGateway(StubModelGateway):
    def __init__(self):
        self.failures_remaining = 1

    def generate_structured(
        self,
        *,
        role: str,
        messages: List[Dict[str, str]],
        output_schema: str,
        policy: Dict[str, str],
        idempotency_key: str,
        attachments: Optional[List[Dict[str, str]]] = None,
    ) -> Dict:
        if role == "evaluator" and self.failures_remaining:
            self.failures_remaining -= 1
            raise RuntimeError("simulated evaluator failure")
        return super().generate_structured(
            role=role,
            messages=messages,
            output_schema=output_schema,
            policy=policy,
            idempotency_key=idempotency_key,
            attachments=attachments,
        )


class BlockingEvaluatorGateway(StubModelGateway):
    def __init__(self):
        self.started = Event()
        self.release = Event()

    def generate_structured(
        self,
        *,
        role: str,
        messages: List[Dict[str, str]],
        output_schema: str,
        policy: Dict[str, str],
        idempotency_key: str,
        attachments: Optional[List[Dict[str, str]]] = None,
    ) -> Dict:
        if role == "evaluator":
            self.started.set()
            if not self.release.wait(timeout=5):
                raise RuntimeError("timed out waiting to release evaluator")
        return super().generate_structured(
            role=role,
            messages=messages,
            output_schema=output_schema,
            policy=policy,
            idempotency_key=idempotency_key,
            attachments=attachments,
        )


class ControlledTutorGateway(StubModelGateway):
    def __init__(self):
        self.calls = []
        self.condition = Condition()
        self.release = Event()

    def stream_text(
        self,
        *,
        role: str,
        messages: List[Dict[str, str]],
        policy: Dict[str, str],
        idempotency_key: str,
        attachments: Optional[List[Dict[str, str]]] = None,
    ) -> Iterable[Dict[str, str]]:
        if role != "tutor":
            raise ValueError(f"Unsupported streaming role: {role}")
        with self.condition:
            self.calls.append(messages)
            self.condition.notify_all()
        if not self.release.wait(timeout=5):
            raise RuntimeError("timed out waiting to release tutor")
        text = f"Async tutor response for {idempotency_key}."
        for chunk in ["Async tutor ", f"response for {idempotency_key}."]:
            yield {"type": "text_delta", "text": chunk}
        yield {
            "type": "message_completed",
            "text": text,
            "provenance": self._provenance(idempotency_key, text),
        }

    def wait_started(self, count: int) -> None:
        with self.condition:
            if not self.condition.wait_for(lambda: len(self.calls) >= count, timeout=5):
                raise AssertionError(f"expected {count} tutor calls, got {len(self.calls)}")


class FailingTutorGateway(StubModelGateway):
    def stream_text(
        self,
        *,
        role: str,
        messages: List[Dict[str, str]],
        policy: Dict[str, str],
        idempotency_key: str,
        attachments: Optional[List[Dict[str, str]]] = None,
    ) -> Iterable[Dict[str, str]]:
        raise RuntimeError("simulated model gateway outage")
        yield {}  # pragma: no cover - unreachable, keeps this a generator like the real gateways


class FailingQuestionGeneratorGateway(StubModelGateway):
    def generate_structured(
        self,
        *,
        role: str,
        messages: List[Dict[str, str]],
        output_schema: str,
        policy: Dict[str, str],
        idempotency_key: str,
        attachments: Optional[List[Dict[str, str]]] = None,
    ) -> Dict:
        if role == "question_generator":
            raise RuntimeError("question generator should not run during concept creation")
        return super().generate_structured(
            role=role,
            messages=messages,
            output_schema=output_schema,
            policy=policy,
            idempotency_key=idempotency_key,
            attachments=attachments,
        )


class ForceLabelEvaluatorGateway(DeterministicModelGateway):
    """Forces every evaluator call to a fixed label, decoupled from answer text content.

    Used to test the async holistic evaluator's non-Again outcome path independently of the
    deterministic evaluator stub's naive keyword matching (which would otherwise re-trigger
    "Again" on any transcript that ever contained the word, even after a later correction).
    """

    def __init__(self, label: str, rating: int):
        self._label = label
        self._rating = rating

    def generate_structured(
        self,
        *,
        role: str,
        messages: List[Dict[str, str]],
        output_schema: str,
        policy: Dict[str, str],
        idempotency_key: str,
        attachments: Optional[List[Dict[str, str]]] = None,
    ) -> Dict:
        if role == "evaluator":
            return {
                "verdict": "graded",
                "user_feedback_markdown": f"Forced {self._label} for test.",
                "diagnosis": {"demonstrated": [], "gaps": [], "next_focus": ""},
                "confidence": 1.0,
                "scheduling_signal": {"contract": SCHEDULING_CONTRACT, "rating": self._rating, "label": self._label},
                "provenance": self._provenance(idempotency_key, "forced"),
            }
        return super().generate_structured(
            role=role, messages=messages, output_schema=output_schema, policy=policy, idempotency_key=idempotency_key,
            attachments=attachments,
        )


class AttachmentCapturingEvaluatorGateway(DeterministicModelGateway):
    """Records whatever `attachments` the evaluator role is called with, so a test can assert on
    it directly rather than inferring it indirectly through a grading outcome."""

    def __init__(self):
        self.last_evaluator_attachments: Optional[List[Dict[str, str]]] = None

    def generate_structured(
        self,
        *,
        role: str,
        messages: List[Dict[str, str]],
        output_schema: str,
        policy: Dict[str, str],
        idempotency_key: str,
        attachments: Optional[List[Dict[str, str]]] = None,
    ) -> Dict:
        if role == "evaluator":
            self.last_evaluator_attachments = attachments
            self.last_evaluator_messages = messages
        return super().generate_structured(
            role=role, messages=messages, output_schema=output_schema, policy=policy, idempotency_key=idempotency_key,
            attachments=attachments,
        )


def _message_value(messages: List[Dict[str, str]], name: str) -> str:
    for message in messages:
        if message.get("name") == name:
            return message.get("content", "")
    return ""


def count_rows(app: TrainerApp, table: str) -> int:
    """Row count for an explicit app instance, unlike EndToEndTests.count_table (always self.app)."""
    return app.store.one(f"SELECT COUNT(*) AS count FROM {table}")["count"]


class StubModelGatewayTests(unittest.TestCase):
    # Ensures the test-local gateway exposes the protocol members TrainerApp needs.
    def test_stub_satisfies_model_gateway_protocol(self):
        self.assertIsInstance(StubModelGateway(), ModelGateway)


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()
        self.app = self.sandbox.app(StubModelGateway())

    def tearDown(self):
        self.sandbox.cleanup()

    def create_concept_with_question(self, app: TrainerApp = None, **kwargs):
        target_app = app or self.app
        result = target_app.create_concept(**kwargs)
        target_app.process_generation_batches()
        return result

    def reset_test_state(self):
        self.app.store.clear_all_tables()
        self.app.git_writer.clear()
        self.assertEqual(self.count_table("decks"), 0)
        self.assertEqual(self.count_table("concepts"), 0)
        self.assertEqual(self.count_table("prepared_questions"), 0)
        self.assertEqual(self.count_table("review_sessions"), 0)
        self.assertEqual(list((self.sandbox.paths()["repo_path"] / "events").glob("**/*.json")), [])

    def count_table(self, table: str) -> int:
        return self.app.store.one(f"SELECT COUNT(*) AS count FROM {table}")["count"]

    def active_question_count(self, deck_id: str) -> int:
        return self.app.store.one(
            """
            SELECT COUNT(*) AS count
            FROM prepared_questions q
            JOIN concepts c ON c.concept_id = q.concept_id
            WHERE c.deck_id = ? AND q.state = 'active'
            """,
            (deck_id,),
        )["count"]

    def review_all_active_items_with_label(self, session: Dict, label: str, key_prefix: str) -> Dict:
        reviewed = 0
        while session["queue_counts"]["has_current"]:
            active = session["active_item"]
            self.assertIsNotNone(active)
            reviewed += 1
            result = self.app.rate_focused_presentation(
                session_id=session["session_id"],
                label=label,
                idempotency_key=f"{key_prefix}-{reviewed}",
            )
            session = result["session"]
        return {"session": session, "reviewed": reviewed}

    # Ensures concept creation only enqueues first-question generation batch work.
    def test_create_concept_queues_initial_generation_batch(self):
        # Use a gateway that would fail if concept creation still called the generator directly.
        app = self.sandbox.app(FailingQuestionGeneratorGateway(), "async-concept")
        deck = app.create_deck(title="Async Deck", idempotency_key="async-deck")["deck"]

        result = app.create_concept(
            deck_id=deck["deck_id"],
            title="Async Concept",
            markdown="Async body",
            idempotency_key="async-concept",
        )

        self.assertEqual(result["generation_batch"]["batch_id"], INITIAL_GENERATION_BATCH_ID)
        self.assertEqual(result["generation_batch"]["purpose"], "initial")
        self.assertEqual(result["generation_batch"]["status"], "pending")
        self.assertEqual(app.store.one("SELECT COUNT(*) AS count FROM concepts")["count"], 1)
        self.assertEqual(app.store.one("SELECT COUNT(*) AS count FROM generation_batches")["count"], 1)
        self.assertEqual(app.store.one("SELECT COUNT(*) AS count FROM generation_batch_concepts")["count"], 1)
        self.assertEqual(app.store.one("SELECT COUNT(*) AS count FROM prepared_questions")["count"], 0)

    # Ensures sessions opened before generation can pick up questions after the worker runs.
    def test_existing_empty_session_picks_up_late_generated_questions(self):
        # Create concepts without processing generation, so the first session starts with no queued work.
        deck = self.app.create_deck(title="Late Generation Deck", idempotency_key="late-generation-deck")["deck"]
        for index in range(2):
            self.app.create_concept(
                deck_id=deck["deck_id"],
                title=f"Late Concept {index + 1}",
                markdown=f"Late body {index + 1}",
                idempotency_key=f"late-concept-{index + 1}",
            )
        empty = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="late-session-empty")["session"]
        self.assertIsNone(empty["active_item"])

        # Once the worker creates active questions, starting again should fill the existing session queue.
        self.app.process_generation_batches()
        resumed = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="late-session-resumed")["session"]

        self.assertIsNotNone(resumed["active_item"])
        self.assertEqual(resumed["active_item"]["source"], "ordinary")
        self.assertEqual(resumed["queue_counts"]["ordinary"], 1)

    # Ensures a replayed Start key does not keep returning an empty pre-generation session view.
    def test_cached_empty_start_session_refreshes_after_generation(self):
        # Cache an empty Start response before the queued concept question has been generated.
        deck = self.app.create_deck(title="Cached Late Deck", idempotency_key="cached-late-deck")["deck"]
        self.app.create_concept(
            deck_id=deck["deck_id"],
            title="Cached Late Concept",
            markdown="Cached late body",
            idempotency_key="cached-late-concept",
        )
        empty = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="cached-late-session")["session"]
        self.assertIsNone(empty["active_item"])

        # Replaying the same Start key after generation should return the fresh active session view.
        self.app.process_generation_batches()
        replayed = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="cached-late-session")["session"]

        self.assertIsNotNone(replayed["active_item"])
        self.assertEqual(replayed["active_item"]["source"], "ordinary")

    # Exercises a multi-deck lifecycle with delete, generation, review, replacement, and retry resume.
    def test_complex_multi_deck_generation_review_retry_scenario(self):
        self.reset_test_state()

        # Add three decks and verify the deck list has exactly the seeded state.
        deck_a = self.app.create_deck(title="A", idempotency_key="complex-deck-a")["deck"]
        deck_b = self.app.create_deck(title="B", idempotency_key="complex-deck-b")["deck"]
        deck_c = self.app.create_deck(title="C", idempotency_key="complex-deck-c")["deck"]
        decks = self.app.list_decks()["decks"]
        self.assertEqual([deck["title"] for deck in decks], ["A", "B", "C"])
        self.assertEqual(self.count_table("decks"), 3)

        # Add concepts only to deck B; question generation should still be pending.
        concept_ids = []
        for index in range(3):
            concept = self.app.create_concept(
                deck_id=deck_b["deck_id"],
                title=f"Concept {index + 1}",
                markdown=f"Body {index + 1}",
                idempotency_key=f"complex-concept-{index + 1}",
            )["concept"]
            concept_ids.append(concept["concept_id"])
        self.assertEqual(self.count_table("concepts"), 3)
        self.assertEqual(self.count_table("prepared_questions"), 0)
        self.assertEqual(self.count_table("generation_batch_concepts"), 3)

        # Running generation should create exactly one active question per B concept.
        self.app.process_generation_batches()
        self.assertEqual(self.active_question_count(deck_a["deck_id"]), 0)
        self.assertEqual(self.active_question_count(deck_b["deck_id"]), 3)
        self.assertEqual(self.active_question_count(deck_c["deck_id"]), 0)
        self.assertEqual(self.count_table("prepared_questions"), 3)

        # Delete the empty deck A and confirm only B/C remain in the projection.
        deleted = self.app.delete_deck(deck_id=deck_a["deck_id"], idempotency_key="complex-delete-a")
        self.assertEqual(deleted["deck"]["title"], "A")
        self.assertEqual([deck["title"] for deck in self.app.list_decks()["decks"]], ["B", "C"])
        self.assertEqual(self.count_table("decks"), 2)

        # Review all current B questions with Good and complete, which creates replacement work.
        first_session = self.app.start_session(deck_id=deck_b["deck_id"], idempotency_key="complex-session-1")["session"]
        self.assertEqual(first_session["queue_counts"]["ordinary"], 2)
        first_pass = self.review_all_active_items_with_label(first_session, "Good", "complex-good")
        self.assertEqual(first_pass["reviewed"], 3)
        self.assertFalse(first_pass["session"]["queue_counts"]["has_current"])
        self.assertEqual(first_pass["session"]["active_item"]["status"], "manual_rated")
        self.assertEqual(self.count_table("review_attempts"), 3)
        # Regeneration is queued immediately by each "Good" rating above, not batched at session
        # close -- finishing the session has nothing left to grade (all three were manually rated).
        pending_before_generate = self.app.store.one(
            "SELECT COUNT(*) AS count FROM generation_batch_concepts WHERE status = 'pending'"
        )["count"]
        self.assertEqual(pending_before_generate, 3)
        self.app.finish_session(
            session_id=first_pass["session"]["session_id"],
            idempotency_key="complex-complete-1",
        )

        # Replacement generation should retire the old questions and leave three active replacements.
        self.app.process_generation_batches()
        self.assertEqual(self.active_question_count(deck_b["deck_id"]), 3)
        self.assertEqual(self.count_table("prepared_questions"), 6)
        retired = self.app.store.one(
            "SELECT COUNT(*) AS count FROM prepared_questions WHERE state = 'retired'"
        )["count"]
        self.assertEqual(retired, 3)

        # Advance the scheduling clock until the replacements are due, then mark them Again.
        due = self.app.store.one("SELECT MAX(next_due_at) AS due FROM schedule_decisions")["due"]
        with patch("services.trainer.app.clock.now", return_value=due):
            second_session = self.app.start_session(deck_id=deck_b["deck_id"], idempotency_key="complex-session-2")["session"]
        failed_question_ids = []
        for index in range(3):
            active = second_session["active_item"]
            self.assertIsNotNone(active)
            self.assertEqual(active["source"], "ordinary")
            failed_question_ids.append(active["question_id"])
            second_session = self.app.rate_focused_presentation(
                session_id=second_session["session_id"],
                label="Again",
                idempotency_key=f"complex-again-{index + 1}",
            )["session"]

        # After three misses, the first miss is already eligible as an in-session retry.
        self.assertEqual(second_session["active_item"]["source"], "retry")
        self.assertEqual(second_session["active_item"]["question_id"], failed_question_ids[0])
        self.app.finish_session(session_id=second_session["session_id"], idempotency_key="complex-stop-2")
        durable_retries = self.app.store.all(
            """
            SELECT question_id FROM prepared_questions
            WHERE retry_enqueued_at IS NOT NULL
            ORDER BY retry_enqueued_at
            """
        )
        self.assertEqual([row["question_id"] for row in durable_retries], failed_question_ids)

        # Starting again should prioritize the durable Again queue; generation has no stopped-session work to process.
        resumed = self.app.start_session(deck_id=deck_b["deck_id"], idempotency_key="complex-session-3")["session"]
        self.assertEqual(resumed["active_item"]["source"], "retry")
        self.assertEqual(resumed["active_item"]["question_id"], failed_question_ids[0])
        self.app.process_generation_batches()
        resumed_again = self.app.start_session(deck_id=deck_b["deck_id"], idempotency_key="complex-session-4")["session"]
        self.assertEqual(resumed_again["session_id"], resumed["session_id"])
        self.assertEqual(resumed_again["active_item"]["question_id"], failed_question_ids[0])

        # Rebuilding from Git should preserve the delete and durable retry markers.
        self.app.rebuild_projection()
        self.assertEqual([deck["title"] for deck in self.app.list_decks()["decks"]], ["B", "C"])
        rebuilt_retries = self.app.store.all(
            """
            SELECT question_id FROM prepared_questions
            WHERE retry_enqueued_at IS NOT NULL
            ORDER BY retry_enqueued_at
            """
        )
        self.assertEqual([row["question_id"] for row in rebuilt_retries], failed_question_ids)
        self.assertEqual(set(concept_ids), {concept["concept_id"] for concept in self.app.get_deck(deck_b["deck_id"])["concepts"]})

    # Exercises deck isolation and the explicit empty-deck deletion rule in a longer setup.
    def test_complex_deck_isolation_and_delete_constraints(self):
        self.reset_test_state()

        # Seed three decks, with learning content only in A and B.
        deck_a = self.app.create_deck(title="Scenario A", idempotency_key="isolation-deck-a")["deck"]
        deck_b = self.app.create_deck(title="Scenario B", idempotency_key="isolation-deck-b")["deck"]
        deck_c = self.app.create_deck(title="Scenario C", idempotency_key="isolation-deck-c")["deck"]
        for deck, prefix in [(deck_a, "a"), (deck_b, "b")]:
            for index in range(2):
                self.app.create_concept(
                    deck_id=deck["deck_id"],
                    title=f"{prefix.upper()} Concept {index + 1}",
                    markdown=f"{prefix} body {index + 1}",
                    idempotency_key=f"isolation-{prefix}-concept-{index + 1}",
                )
        self.assertEqual(self.count_table("decks"), 3)
        self.assertEqual(self.count_table("concepts"), 4)
        self.assertEqual(self.count_table("prepared_questions"), 0)

        # Generation should fill A and B independently while C stays empty.
        self.app.process_generation_batches()
        self.assertEqual(self.active_question_count(deck_a["deck_id"]), 2)
        self.assertEqual(self.active_question_count(deck_b["deck_id"]), 2)
        self.assertEqual(self.active_question_count(deck_c["deck_id"]), 0)

        # Empty deck C can be deleted, but a deck with concepts must fail loudly.
        self.app.delete_deck(deck_id=deck_c["deck_id"], idempotency_key="isolation-delete-c")
        with self.assertRaisesRegex(AppError, "Only empty decks can be deleted"):
            self.app.delete_deck(deck_id=deck_a["deck_id"], idempotency_key="isolation-delete-a")
        self.assertEqual([deck["title"] for deck in self.app.list_decks()["decks"]], ["Scenario A", "Scenario B"])

        # Reviewing B must not consume A's questions or create retries for A.
        session_b = self.app.start_session(deck_id=deck_b["deck_id"], idempotency_key="isolation-session-b")["session"]
        reviewed_b = self.review_all_active_items_with_label(session_b, "Good", "isolation-good-b")
        self.assertEqual(reviewed_b["reviewed"], 2)
        self.app.finish_session(session_id=reviewed_b["session"]["session_id"], idempotency_key="isolation-complete-b")
        self.assertEqual(self.active_question_count(deck_a["deck_id"]), 2)
        self.assertEqual(self.active_question_count(deck_b["deck_id"]), 2)
        self.assertEqual(
            self.app.store.one("SELECT COUNT(*) AS count FROM prepared_questions WHERE retry_enqueued_at IS NOT NULL")[
                "count"
            ],
            0,
        )

    # Exercises late question generation while an already-started session stays active.
    def test_complex_active_session_picks_up_late_generated_questions(self):
        self.reset_test_state()

        # Start with one generated question so the first session can open normally.
        deck = self.app.create_deck(title="Late Active Deck", idempotency_key="late-active-deck")["deck"]
        first_concept = self.create_concept_with_question(
            deck_id=deck["deck_id"],
            title="Late Active Concept 1",
            markdown="Late active body 1",
            idempotency_key="late-active-concept-1",
        )["concept"]
        self.assertEqual(self.active_question_count(deck["deck_id"]), 1)

        # Add more concepts while the review session is already open; they should queue generation only.
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="late-active-session")["session"]
        self.assertEqual(session["active_item"]["concept_id"], first_concept["concept_id"])
        self.assertEqual(session["queue_counts"]["ordinary"], 0)
        late_concepts = []
        for index in range(2, 4):
            concept = self.app.create_concept(
                deck_id=deck["deck_id"],
                title=f"Late Active Concept {index}",
                markdown=f"Late active body {index}",
                idempotency_key=f"late-active-concept-{index}",
            )["concept"]
            late_concepts.append(concept["concept_id"])
        self.assertEqual(self.count_table("concepts"), 3)
        self.assertEqual(self.active_question_count(deck["deck_id"]), 1)

        # Resolving the only known current question leaves the active session temporarily empty.
        session = self.app.rate_focused_presentation(
            session_id=session["session_id"],
            label="Good",
            idempotency_key="late-active-good-1",
        )["session"]
        self.assertFalse(session["queue_counts"]["has_current"])
        self.assertEqual(session["queue_counts"]["ordinary"], 0)

        # Once generation finishes, starting again reuses the active session and queues the new questions.
        self.app.process_generation_batches()
        resumed = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="late-active-session-resume")["session"]
        self.assertIn(resumed["active_item"]["concept_id"], late_concepts)
        self.assertEqual(resumed["active_item"]["source"], "ordinary")
        self.assertEqual(resumed["queue_counts"]["ordinary"], 1)

        reviewed = self.review_all_active_items_with_label(resumed, "Good", "late-active-late-good")
        self.assertEqual(reviewed["reviewed"], 2)
        self.app.finish_session(
            session_id=reviewed["session"]["session_id"],
            idempotency_key="late-active-complete",
        )
        self.assertEqual(self.count_table("review_attempts"), 3)

    # Exercises projection rebuild after focus and tutor events, before the session is closed.
    def test_complex_projection_rebuild_preserves_active_focus_and_chat(self):
        self.reset_test_state()

        # Open two presentations, then focus back to the first after recording a tutor exchange.
        deck = self.app.create_deck(title="Projection Chat Deck", idempotency_key="projection-chat-deck")["deck"]
        for index in range(2):
            self.create_concept_with_question(
                deck_id=deck["deck_id"],
                title=f"Projection Chat Concept {index + 1}",
                markdown=f"Projection chat body {index + 1}",
                idempotency_key=f"projection-chat-concept-{index + 1}",
            )
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="projection-chat-session")["session"]
        first = session["active_item"]
        list(
            self.app.tutor_stream(
                session_id=session["session_id"],
                message="explain this one",
                idempotency_key="projection-chat-tutor",
            )
        )
        advanced = self.app.advance_session(
            session_id=session["session_id"],
            idempotency_key="projection-chat-next",
        )["session"]
        second = advanced["active_item"]
        refocused = self.app.focus_presentation(
            session_id=session["session_id"],
            presentation_id=first["presentation_id"],
            idempotency_key="projection-chat-focus-first",
        )["session"]
        self.assertEqual(refocused["active_item"]["presentation_id"], first["presentation_id"])
        self.assertEqual(refocused["queue_state"]["current"]["question_id"], second["question_id"])
        self.assertEqual(len(refocused["active_item"]["messages"]), 2)
        self.assertEqual(refocused["active_item"]["tutor_state"], "completed")

        # Rebuilding from Git should preserve the focused chat and the independent queue cursor.
        self.app.rebuild_projection()
        rebuilt = self.app.get_session(session["session_id"])["session"]
        self.assertEqual(rebuilt["active_item"]["presentation_id"], first["presentation_id"])
        self.assertEqual(rebuilt["queue_state"]["current"]["question_id"], second["question_id"])
        self.assertEqual(len(rebuilt["active_item"]["messages"]), 2)
        self.assertEqual(rebuilt["active_item"]["messages"][0]["content"], "explain this one")
        self.assertEqual(rebuilt["active_item"]["tutor_state"], "completed")

        # Rating the old focused chat should not lose the second question as the actual queue current.
        rated_first = self.app.rate_focused_presentation(
            session_id=session["session_id"],
            label="Good",
            idempotency_key="projection-chat-rate-first",
        )["session"]
        self.assertEqual(rated_first["queue_state"]["current"]["question_id"], second["question_id"])
        self.app.focus_presentation(
            session_id=session["session_id"],
            presentation_id=second["presentation_id"],
            idempotency_key="projection-chat-focus-second",
        )
        rated_second = self.app.rate_focused_presentation(
            session_id=session["session_id"],
            label="Good",
            idempotency_key="projection-chat-rate-second",
        )["session"]
        self.assertFalse(rated_second["queue_counts"]["has_current"])

    # Before message_attachments existed, tutor_messages' projector branch never carried
    # attachment_path/attachment_media_type into the rebuilt row at all (concept_chat_messages'
    # branch did) -- a tutor-chat attachment was silently lost on --rebuild-projection. Also
    # exercises multiple attachments on one message, in send order, surviving rebuild.
    def test_rebuild_projection_preserves_multiple_tutor_message_attachments_in_order(self):
        deck = self.app.create_deck(title="Attachment Rebuild Deck", idempotency_key="attach-rebuild-deck")["deck"]
        self.create_concept_with_question(
            deck_id=deck["deck_id"], title="Attachment Rebuild", markdown="Attachment rebuild body",
            idempotency_key="attach-rebuild-concept",
        )
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="attach-rebuild-session")["session"]
        image_b64 = base64.b64encode(b"fake png bytes").decode("ascii")
        pdf_b64 = base64.b64encode(b"%PDF-fake contents").decode("ascii")
        list(
            self.app.tutor_stream(
                session_id=session["session_id"],
                message="here's a diagram and the paper it's from",
                idempotency_key="attach-rebuild-chat",
                attachments=[
                    {"media_type": "image/png", "data_base64": image_b64, "filename": "diagram.png"},
                    {"media_type": "application/pdf", "data_base64": pdf_b64, "filename": "paper.pdf"},
                ],
            )
        )

        def user_message_attachments():
            refreshed = self.app.get_session(session["session_id"])["session"]
            user_message = next(m for m in refreshed["active_item"]["messages"] if m["role"] == "user")
            return user_message["attachments"]

        before = user_message_attachments()
        self.assertEqual([a["media_type"] for a in before], ["image/png", "application/pdf"])
        self.assertEqual([a["filename"] for a in before], ["diagram.png", "paper.pdf"])

        self.app.rebuild_projection()
        after = user_message_attachments()
        self.assertEqual(after, before)

    # Exercises repeated idempotency keys interleaved with worker runs and session mutations.
    def test_complex_idempotency_replays_across_generation_and_review(self):
        self.reset_test_state()

        # Replaying creation keys should return cached records without multiplying rows.
        deck = self.app.create_deck(title="Replay Deck", idempotency_key="replay-deck")["deck"]
        same_deck = self.app.create_deck(title="Replay Deck", idempotency_key="replay-deck")["deck"]
        self.assertEqual(same_deck["deck_id"], deck["deck_id"])
        self.assertEqual(self.count_table("decks"), 1)
        concept = self.app.create_concept(
            deck_id=deck["deck_id"],
            title="Replay Concept",
            markdown="Replay body",
            idempotency_key="replay-concept",
        )["concept"]
        same_concept = self.app.create_concept(
            deck_id=deck["deck_id"],
            title="Replay Concept",
            markdown="Replay body",
            idempotency_key="replay-concept",
        )["concept"]
        self.assertEqual(same_concept["concept_id"], concept["concept_id"])
        self.assertEqual(self.count_table("concepts"), 1)
        self.assertEqual(self.count_table("generation_batch_concepts"), 1)

        # Re-running generation and Start should reuse existing work rather than duplicate it.
        self.app.process_generation_batches()
        self.app.process_generation_batches()
        self.assertEqual(self.count_table("prepared_questions"), 1)
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="replay-session")["session"]
        same_session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="replay-session")["session"]
        self.assertEqual(same_session["session_id"], session["session_id"])
        self.assertEqual(same_session["active_item"]["question_id"], session["active_item"]["question_id"])

        # Replaying reveal/rating should preserve one attempt, one decision -- and one immediately
        # queued regeneration, not a duplicate.
        self.app.show_answer(session_id=session["session_id"], idempotency_key="replay-reveal")
        self.app.show_answer(session_id=session["session_id"], idempotency_key="replay-reveal")
        rated = self.app.rate_focused_presentation(
            session_id=session["session_id"],
            label="Easy",
            idempotency_key="replay-rating",
        )
        repeated_rating = self.app.rate_focused_presentation(
            session_id=session["session_id"],
            label="Easy",
            idempotency_key="replay-rating",
        )
        self.assertEqual(repeated_rating["attempt"]["attempt_id"], rated["attempt"]["attempt_id"])
        self.assertEqual(self.count_table("review_attempts"), 1)
        self.assertEqual(self.count_table("schedule_decisions"), 1)
        self.assertEqual(
            self.app.store.one(
                "SELECT COUNT(*) AS count FROM generation_batch_concepts WHERE concept_id = ? AND status = 'pending'",
                (concept["concept_id"],),
            )["count"],
            1,
        )
        closed = self.app.finish_session(
            session_id=session["session_id"],
            idempotency_key="replay-complete",
        )
        repeated_closed = self.app.finish_session(
            session_id=session["session_id"],
            idempotency_key="replay-complete",
        )
        self.assertEqual(repeated_closed["session"]["session_id"], closed["session"]["session_id"])
        self.app.process_generation_batches()
        self.app.process_generation_batches()
        self.assertEqual(self.count_table("prepared_questions"), 2)

    # Exercises a session mixing tutor discussion, manual feedback, retries, and close-time evaluation.
    def test_complex_mixed_tutor_manual_retry_close_scenario(self):
        self.reset_test_state()

        # Seed three questions so one can go to tutor, two can receive manual ratings, and one retry remains.
        deck = self.app.create_deck(title="Mixed Deck", idempotency_key="mixed-deck")["deck"]
        for index in range(3):
            self.create_concept_with_question(
                deck_id=deck["deck_id"],
                title=f"Mixed Concept {index + 1}",
                markdown=f"Mixed body {index + 1}",
                idempotency_key=f"mixed-concept-{index + 1}",
            )
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="mixed-session")["session"]
        first = session["active_item"]
        list(self.app.tutor_stream(session_id=session["session_id"], message="talk through first", idempotency_key="mixed-tutor"))
        self.assertEqual(self.count_table("tutor_messages"), 2)
        self.assertEqual(self.count_table("review_attempts"), 0)

        # Move on without rating the tutor-discussed question, then mark the second question Again.
        session = self.app.advance_session(session_id=session["session_id"], idempotency_key="mixed-next-1")["session"]
        second = session["active_item"]
        self.assertNotEqual(second["question_id"], first["question_id"])
        session = self.app.rate_focused_presentation(
            session_id=session["session_id"],
            label="Again",
            idempotency_key="mixed-again-second",
        )["session"]
        self.assertEqual(self.count_table("review_attempts"), 1)
        self.assertEqual(session["queue_counts"]["retries"], 1)

        # Mark the third question Good; the failed second question should become the current retry.
        third = session["active_item"]
        self.assertEqual(third["source"], "ordinary")
        session = self.app.rate_focused_presentation(
            session_id=session["session_id"],
            label="Good",
            idempotency_key="mixed-good-third",
        )["session"]
        self.assertEqual(session["active_item"]["source"], "retry")
        self.assertEqual(session["active_item"]["question_id"], second["question_id"])

        # Finishing grades the tutor-only discussion immediately (not deferred to a worker batch)
        # and persists the unresolved retry for the next session.
        self.app.finish_session(session_id=session["session_id"], idempotency_key="mixed-stop")
        self.assertEqual(self.count_table("review_attempts"), 3)
        self.assertEqual(self.count_table("assessments"), 3)
        durable_retry = self.app.store.one(
            "SELECT question_id FROM prepared_questions WHERE retry_enqueued_at IS NOT NULL"
        )
        self.assertEqual(durable_retry["question_id"], second["question_id"])

        resumed = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="mixed-session-resume")["session"]
        self.assertEqual(resumed["active_item"]["source"], "retry")
        self.assertEqual(resumed["active_item"]["question_id"], second["question_id"])

    # Exercises updating a concept after enqueue but before generation.
    def test_complex_update_before_generation_uses_latest_concept_text(self):
        self.reset_test_state()

        # Create a concept, then update it before the generation worker sees the pending batch item.
        deck = self.app.create_deck(title="Update Before Generation Deck", idempotency_key="update-before-deck")["deck"]
        concept = self.app.create_concept(
            deck_id=deck["deck_id"],
            title="Old Title",
            markdown="Old body",
            idempotency_key="update-before-concept",
        )["concept"]
        self.assertEqual(self.count_table("prepared_questions"), 0)
        updated = self.app.update_concept(
            concept_id=concept["concept_id"],
            title="New Title",
            markdown="New body",
            idempotency_key="update-before-edit",
        )["concept"]
        self.assertEqual(updated["title"], "New Title")
        self.assertEqual(updated["markdown"], "New body")

        # Generation should use the latest projection row and remain idempotent on later worker runs.
        self.app.process_generation_batches()
        question = self.app.store.one("SELECT * FROM prepared_questions")
        self.assertIn("New Title", question["user_question_markdown"])
        self.assertIn("New body", question["hidden_reference_answer"])
        self.assertEqual(self.active_question_count(deck["deck_id"]), 1)
        self.app.process_generation_batches()
        self.assertEqual(self.count_table("prepared_questions"), 1)

        # Rebuilding from events should preserve both the update and the generated question.
        self.app.rebuild_projection()
        rebuilt = self.app.get_concept(concept["concept_id"])
        self.assertEqual(rebuilt["concept"]["title"], "New Title")
        self.assertIn("New Title", rebuilt["active_question"]["user_question_markdown"])

    # Proves the deterministic deck-review-worker-projection flow end to end.
    def test_architectural_acceptance_stub_flow(self):
        # Seed a deck with three concepts so one failed question can wait behind ordinary work.
        deck = self.app.create_deck(title="Stub Deck", idempotency_key="deck")["deck"]
        for index in range(3):
            self.create_concept_with_question(
                deck_id=deck["deck_id"],
                title=f"Concept {index + 1}",
                markdown=f"Markdown body {index + 1}",
                idempotency_key=f"concept-{index + 1}",
            )

        # Start review and mark the first question Again, which should enqueue it as a retry.
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="session")["session"]
        first = session["active_item"]
        self.app.submit_attempt(
            session_id=session["session_id"],
            concept_id=first["concept_id"],
            question_id=first["question_id"],
            answer_markdown="again",
            idempotency_key="attempt-1",
        )

        # Work through other questions first so the user is not immediately hammered by the failed item.
        for key in ["attempt-2", "attempt-3"]:
            session = self.app.get_next(session["session_id"])["session"]
            self.assertNotEqual(session["active_item"]["question_id"], first["question_id"])
            self.app.submit_attempt(
                session_id=session["session_id"],
                concept_id=session["active_item"]["concept_id"],
                question_id=session["active_item"]["question_id"],
                answer_markdown="good",
                idempotency_key=key,
            )

        # After enough ordinary work, the retry must reuse the exact same question and visible text.
        session = self.app.get_next(session["session_id"])["session"]
        retry = session["active_item"]
        self.assertEqual(retry["question_id"], first["question_id"])
        self.assertEqual(retry["user_question_markdown"], first["user_question_markdown"])
        self.app.submit_attempt(
            session_id=session["session_id"],
            concept_id=retry["concept_id"],
            question_id=retry["question_id"],
            answer_markdown="good",
            idempotency_key="attempt-4",
        )

        # Each non-Again answer above already queued its own replacement immediately -- finishing
        # (twice, idempotently) has nothing further to grade or queue.
        session = self.app.get_next(session["session_id"])["session"]
        self.assertIsNone(session["active_item"])
        closed = self.app.finish_session(session_id=session["session_id"], idempotency_key="complete")
        repeated = self.app.finish_session(session_id=session["session_id"], idempotency_key="complete")
        self.assertEqual(closed["session"]["session_id"], repeated["session"]["session_id"])

        # Running the worker twice should not duplicate replacement questions.
        self.app.process_generation_batches()
        question_count_after_first_run = self.app.store.one("SELECT COUNT(*) AS count FROM prepared_questions")["count"]
        self.app.process_generation_batches()
        question_count_after_second_run = self.app.store.one("SELECT COUNT(*) AS count FROM prepared_questions")["count"]
        self.assertEqual(question_count_after_first_run, question_count_after_second_run)

        # Rebuild from Git and confirm the canonical records survived projection.
        schedules_before = self.app.store.all("SELECT * FROM schedule_decisions ORDER BY decision_id")
        memory_before = self.app._latest_schedule_state(first["concept_id"])
        self.assertEqual(memory_before["scheduler"], "py-fsrs")
        self.assertEqual(memory_before["reps"], 2)
        self.assertEqual(memory_before["lapses"], 1)
        self.app.rebuild_projection()
        self.assertEqual(
            self.app.store.all("SELECT * FROM schedule_decisions ORDER BY decision_id"), schedules_before
        )
        self.assertEqual(self.app._latest_schedule_state(first["concept_id"]), memory_before)
        # A reconstructed memory state must produce the same subsequent review.
        replay_assessment = {
            "assessment_id": "projection-replay", "concept_id": first["concept_id"],
            "assessed_at": memory_before["due"],
            "scheduling_signal": {"contract": SCHEDULING_CONTRACT, "rating": 3, "label": "Good"},
        }
        self.assertEqual(
            self.app.scheduler.decide(assessment=replay_assessment, previous_state=memory_before, decision_id="replay"),
            self.app.scheduler.decide(
                assessment=replay_assessment,
                previous_state=self.app._latest_schedule_state(first["concept_id"]), decision_id="replay"
            ),
        )
        self.assertEqual(self.app.store.one("SELECT COUNT(*) AS count FROM decks")["count"], 1)
        self.assertEqual(self.app.store.one("SELECT COUNT(*) AS count FROM concepts")["count"], 3)
        self.assertEqual(self.app.store.one("SELECT COUNT(*) AS count FROM review_attempts")["count"], 4)
        self.assertEqual(self.app.store.one("SELECT COUNT(*) AS count FROM assessments")["count"], 4)
        self.assertEqual(self.app.store.one("SELECT COUNT(*) AS count FROM schedule_decisions")["count"], 4)
        self.assertEqual(
            self.app.store.one(
                "SELECT COUNT(*) AS count FROM generation_batch_concepts WHERE batch_id = ? AND status = 'completed'",
                (REPLACEMENT_GENERATION_BATCH_ID,),
            )["count"],
            3,
        )
        # Because the generation worker ran, the failed concept should now have one active replacement question.
        active_first_questions = self.app.store.all(
            "SELECT * FROM prepared_questions WHERE concept_id = ? AND state = 'active'",
            (first["concept_id"],),
        )
        self.assertEqual(len(active_first_questions), 1)
        self.assertNotEqual(active_first_questions[0]["question_id"], first["question_id"])

    # Ensures multiple unresolved Again retries are first after stopping and resuming.
    def test_stop_resume_makes_multiple_retries_immediately_available(self):
        # Seed five concepts so the stopped session has retries and ordinary work left.
        deck = self.app.create_deck(title="Resume Deck", idempotency_key="resume-deck")["deck"]
        for index in range(5):
            self.create_concept_with_question(
                deck_id=deck["deck_id"],
                title=f"Resume Concept {index + 1}",
                markdown=f"Resume body {index + 1}",
                idempotency_key=f"resume-concept-{index + 1}",
            )

        # Mark the first three presented questions Again, collecting their exact question IDs.
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="resume-session")["session"]
        failed_question_ids = []
        for index in range(3):
            active = session["active_item"]
            failed_question_ids.append(active["question_id"])
            self.app.submit_attempt(
                session_id=session["session_id"],
                concept_id=active["concept_id"],
                question_id=active["question_id"],
                answer_markdown="again",
                idempotency_key=f"resume-attempt-{index + 1}",
            )
            if index < 2:
                session = self.app.get_next(session["session_id"])["session"]

        # Stopping and starting later should present those failed questions before ordinary work.
        self.app.finish_session(session_id=session["session_id"], idempotency_key="resume-stop")
        durable_retries = self.app.store.all(
            """
            SELECT question_id FROM prepared_questions
            WHERE retry_enqueued_at IS NOT NULL
            ORDER BY retry_enqueued_at
            """
        )
        self.assertEqual([row["question_id"] for row in durable_retries], failed_question_ids)

        # Rebuilding from events should preserve the durable retry markers without reading the stopped queue directly.
        self.app.rebuild_projection()
        rebuilt_retries = self.app.store.all(
            """
            SELECT question_id FROM prepared_questions
            WHERE retry_enqueued_at IS NOT NULL
            ORDER BY retry_enqueued_at
            """
        )
        self.assertEqual([row["question_id"] for row in rebuilt_retries], failed_question_ids)

        resumed = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="resume-session-2")["session"]
        resumed_retry_ids = []
        for index in range(3):
            active = resumed["active_item"]
            resumed_retry_ids.append(active["question_id"])
            self.assertEqual(active["source"], "retry")
            self.app.submit_attempt(
                session_id=resumed["session_id"],
                concept_id=active["concept_id"],
                question_id=active["question_id"],
                answer_markdown="good",
                idempotency_key=f"resume-retry-{index + 1}",
            )
            resumed = self.app.get_next(resumed["session_id"])["session"]

        self.assertEqual(resumed_retry_ids, failed_question_ids)
        remaining_retry_count = self.app.store.one(
            "SELECT COUNT(*) AS count FROM prepared_questions WHERE retry_enqueued_at IS NOT NULL"
        )["count"]
        self.assertEqual(remaining_retry_count, 0)

    # Ensures starting an active session advances queued work when no item is current.
    def test_start_existing_active_session_with_queued_work_selects_next(self):
        # Seed enough work for an active session to have queued ordinary work after one answer.
        deck = self.app.create_deck(title="Existing Session Deck", idempotency_key="existing-deck")["deck"]
        for index in range(2):
            self.create_concept_with_question(
                deck_id=deck["deck_id"],
                title=f"Existing Concept {index + 1}",
                markdown=f"Existing body {index + 1}",
                idempotency_key=f"existing-concept-{index + 1}",
            )

        # Answer the first item so the session is still active but has no current question selected.
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="existing-session")["session"]
        first = session["active_item"]
        self.app.submit_attempt(
            session_id=session["session_id"],
            concept_id=first["concept_id"],
            question_id=first["question_id"],
            answer_markdown="good",
            idempotency_key="existing-attempt",
        )

        # Starting again should advance the existing session instead of rendering "No queued question."
        resumed = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="existing-session-2")["session"]

        self.assertIsNotNone(resumed["active_item"])
        self.assertEqual(resumed["queue_counts"]["ordinary"], 0)
        self.assertEqual(resumed["active_item"]["source"], "ordinary")

    def _deck_with_concepts(self, name: str, count: int) -> str:
        deck = self.app.create_deck(title=name, idempotency_key=f"{name}-deck")["deck"]
        for index in range(count):
            self.create_concept_with_question(
                deck_id=deck["deck_id"],
                title=f"{name} {index + 1}",
                markdown=f"{name} body {index + 1}",
                idempotency_key=f"{name}-concept-{index + 1}",
            )
        return deck["deck_id"]

    # Rating the last queued card ends the session; it survives a projection rebuild as completed.
    def test_rating_the_last_card_finishes_the_session(self):
        deck_id = self._deck_with_concepts("auto-rate", 1)
        session = self.app.start_session(deck_id=deck_id, idempotency_key="auto-rate-session")["session"]
        result = self.app.rate_focused_presentation(
            session_id=session["session_id"], label="Good", idempotency_key="auto-rate-good"
        )
        self.assertEqual(result["session"]["status"], "completed")
        self.app.rebuild_projection()
        self.assertEqual(self.app.get_session(session["session_id"])["session"]["status"], "completed")

    # An Again rating re-queues the card, so the session keeps going until it's rated otherwise.
    def test_again_on_the_last_card_keeps_the_session_open(self):
        deck_id = self._deck_with_concepts("auto-again", 1)
        session = self.app.start_session(deck_id=deck_id, idempotency_key="auto-again-session")["session"]
        result = self.app.rate_focused_presentation(
            session_id=session["session_id"], label="Again", idempotency_key="auto-again-again"
        )
        self.assertEqual(result["session"]["status"], "active")
        self.assertTrue(result["session"]["queue_counts"]["has_current"])

    # Next past the last card (no chat) ends the session.
    def test_next_past_the_last_card_finishes_the_session(self):
        deck_id = self._deck_with_concepts("auto-next", 1)
        session = self.app.start_session(deck_id=deck_id, idempotency_key="auto-next-session")["session"]
        result = self.app.advance_session(session_id=session["session_id"], idempotency_key="auto-next-next")
        self.assertEqual(result["session"]["status"], "completed")

    # Starting a deck with nothing due doesn't leave an empty session open.
    def test_starting_with_nothing_due_finishes_immediately(self):
        deck = self.app.create_deck(title="Nothing due", idempotency_key="nothing-due-deck")["deck"]
        self.app.create_concept(deck_id=deck["deck_id"], title="Ungenerated", markdown="body", idempotency_key="nothing-due-concept")
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="nothing-due-session")["session"]
        self.assertEqual(session["status"], "completed")
        # Once questions exist, Start opens a fresh session rather than the finished one.
        self.app.process_generation_batches()
        fresh = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="nothing-due-session-2")["session"]
        self.assertEqual(fresh["status"], "active")
        self.assertNotEqual(fresh["session_id"], session["session_id"])
        self.assertIsNotNone(fresh["active_item"])

    # A question generated while the session is still running is appended, not lost to auto-finish.
    def test_late_question_is_appended_instead_of_finishing(self):
        deck_id = self._deck_with_concepts("auto-late", 1)
        session = self.app.start_session(deck_id=deck_id, idempotency_key="auto-late-session")["session"]
        self.create_concept_with_question(
            deck_id=deck_id, title="auto-late extra", markdown="extra body", idempotency_key="auto-late-extra"
        )
        result = self.app.rate_focused_presentation(
            session_id=session["session_id"], label="Good", idempotency_key="auto-late-good"
        )
        self.assertEqual(result["session"]["status"], "active")
        self.assertEqual(result["session"]["active_item"]["concept_title"], "auto-late extra")

    # An ungraded tutor chat keeps the session open after the queue runs out; finishing that last
    # open chat (Finish Concept) then ends it.
    def test_open_chat_keeps_session_open_until_finish_concept(self):
        deck_id = self._deck_with_concepts("auto-chat", 1)
        session = self.app.start_session(deck_id=deck_id, idempotency_key="auto-chat-session")["session"]
        presentation_id = session["active_item"]["presentation_id"]
        list(self.app.tutor_stream(session_id=session["session_id"], message="I nailed it", idempotency_key="auto-chat-msg"))
        after_next = self.app.advance_session(session_id=session["session_id"], idempotency_key="auto-chat-next")
        self.assertEqual(after_next["session"]["status"], "active")
        self.assertFalse(after_next["session"]["queue_counts"]["has_current"])
        finished = self.app.finish_presentation(
            session_id=session["session_id"], presentation_id=presentation_id, idempotency_key="auto-chat-finish"
        )
        self.assertEqual(finished["session"]["status"], "completed")

    # Finish Session still ends a session with open chats in one step, grading each of them.
    def test_finish_session_closes_open_chats_after_the_queue_runs_out(self):
        deck_id = self._deck_with_concepts("auto-finish-all", 2)
        session = self.app.start_session(deck_id=deck_id, idempotency_key="auto-finish-all-session")["session"]
        list(self.app.tutor_stream(session_id=session["session_id"], message="I nailed it", idempotency_key="auto-finish-all-msg"))
        self.app.advance_session(session_id=session["session_id"], idempotency_key="auto-finish-all-next")
        after_rating = self.app.rate_focused_presentation(
            session_id=session["session_id"], label="Good", idempotency_key="auto-finish-all-good"
        )
        self.assertEqual(after_rating["session"]["status"], "active")
        closed = self.app.finish_session(session_id=session["session_id"], idempotency_key="auto-finish-all-finish")
        self.assertEqual(closed["session"]["status"], "completed")
        self.assertEqual(self.count_table("assessments"), 2)

    # Ensures missing presentation state fails loudly instead of being silently repaired.
    def test_session_response_rejects_current_without_focused_presentation(self):
        # Break the invariant deliberately: every queue current item must have a focused presentation.
        deck = self.app.create_deck(title="Current Invariant Deck", idempotency_key="current-invariant-deck")["deck"]
        self.create_concept_with_question(
            deck_id=deck["deck_id"],
            title="Current Invariant Concept",
            markdown="Current invariant body",
            idempotency_key="current-invariant-concept",
        )
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="current-invariant-session")["session"]
        with self.app.store.connect() as conn:
            conn.execute("DELETE FROM review_presentations")
            conn.execute(
                "UPDATE review_sessions SET focused_presentation_id = NULL WHERE session_id = ?",
                (session["session_id"],),
            )

        with self.assertRaisesRegex(AppError, "missing its focused presentation"):
            self.app.get_session(session["session_id"])

    # Ensures invalid cached session responses fail instead of bypassing the session invariant.
    def test_cached_session_response_rejects_missing_active_item(self):
        # Simulate a cached idempotency response from an invalid local DB state.
        deck = self.app.create_deck(title="Cached Invariant Deck", idempotency_key="cached-invariant-deck")["deck"]
        cached_response = {
            "session": {
                "deck_id": deck["deck_id"],
                "active_item": None,
                "queue_counts": {"has_current": True, "ordinary": 1, "retries": 0},
            }
        }
        with self.app.store.connect() as conn:
            conn.execute(
                """
                INSERT INTO idempotency_keys
                (key, operation, status, response_json, error_json, created_at, updated_at)
                VALUES (?, ?, 'succeeded', ?, NULL, 'now', 'now')
                """,
                ("cached-invalid-session", f"start_session:{IDEMPOTENCY_NAMESPACE}", dumps(cached_response)),
            )

        with self.assertRaisesRegex(AppError, "Cached session response is missing its focused presentation"):
            self.app.start_session(deck_id=deck["deck_id"], idempotency_key="cached-invalid-session")

    # Ensures retrying the same HTTP mutation key does not duplicate an attempt.
    def test_reused_attempt_idempotency_key_returns_saved_response(self):
        # Seed one active question and submit a normal answer once.
        deck = self.app.create_deck(title="Idempotency Deck", idempotency_key="idem-deck")["deck"]
        self.create_concept_with_question(
            deck_id=deck["deck_id"],
            title="Idempotency Concept",
            markdown="Idempotency body",
            idempotency_key="idem-concept",
        )
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="idem-session")["session"]
        active = session["active_item"]

        first = self.app.submit_attempt(
            session_id=session["session_id"],
            concept_id=active["concept_id"],
            question_id=active["question_id"],
            answer_markdown="good",
            idempotency_key="idem-attempt",
        )

        # A connection-drop retry should use the same key and receive the saved response.
        repeated = self.app.submit_attempt(
            session_id=session["session_id"],
            concept_id=active["concept_id"],
            question_id=active["question_id"],
            answer_markdown="good",
            idempotency_key="idem-attempt",
        )

        self.assertEqual(repeated["attempt"]["attempt_id"], first["attempt"]["attempt_id"])
        self.assertEqual(self.app.store.one("SELECT COUNT(*) AS count FROM review_attempts")["count"], 1)
        self.assertEqual(self.app.store.one("SELECT COUNT(*) AS count FROM assessments")["count"], 1)
        self.assertEqual(self.app.store.one("SELECT COUNT(*) AS count FROM schedule_decisions")["count"], 1)

    # Ensures concurrent duplicate submits cannot double-apply after the first key claim.
    def test_concurrent_duplicate_attempts_only_record_one_answer(self):
        # Seed one active question, then fire two same-question submissions at once.
        deck = self.app.create_deck(title="Double Click Deck", idempotency_key="double-deck")["deck"]
        self.create_concept_with_question(
            deck_id=deck["deck_id"],
            title="Double Click Concept",
            markdown="Double click body",
            idempotency_key="double-concept",
        )
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="double-session")["session"]
        active = session["active_item"]

        def submit(key):
            try:
                return self.app.submit_attempt(
                    session_id=session["session_id"],
                    concept_id=active["concept_id"],
                    question_id=active["question_id"],
                    answer_markdown="good",
                    idempotency_key=key,
                )
            except AppError as exc:
                return {"error": str(exc)}

        # The same idempotency key models frontend retry reuse for one logical click.
        with ThreadPoolExecutor(max_workers=2) as executor:
            same_key_results = list(executor.map(submit, ["double-attempt", "double-attempt"]))

        successes = [result for result in same_key_results if "attempt" in result]
        errors = [result for result in same_key_results if "error" in result]
        self.assertEqual(self.app.store.one("SELECT COUNT(*) AS count FROM review_attempts")["count"], 1)
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["error"], "Mutation is already in progress")

        # Once the first request finishes, replaying the same key returns the saved response.
        replayed = submit("double-attempt")
        self.assertEqual(replayed["attempt"]["attempt_id"], successes[0]["attempt"]["attempt_id"])

        # A later stale duplicate with a new key is rejected instead of creating another attempt.
        stale_result = submit("double-attempt-new-key")
        self.assertIn("error", stale_result)
        self.assertEqual(self.app.store.one("SELECT COUNT(*) AS count FROM review_attempts")["count"], 1)

    # Ensures a slow evaluator does not block unrelated idempotent mutations.
    def test_pending_assessment_does_not_block_unrelated_mutation(self):
        # Block evaluation after the attempt is durable, then create an unrelated deck.
        gateway = BlockingEvaluatorGateway()
        app = self.sandbox.app(gateway, "blocking")
        deck = app.create_deck(title="Blocking Deck", idempotency_key="blocking-deck")["deck"]
        self.create_concept_with_question(
            app,
            deck_id=deck["deck_id"],
            title="Blocking Concept",
            markdown="Blocking body",
            idempotency_key="blocking-concept",
        )
        session = app.start_session(deck_id=deck["deck_id"], idempotency_key="blocking-session")["session"]
        active = session["active_item"]

        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(
                app.submit_attempt,
                session_id=session["session_id"],
                concept_id=active["concept_id"],
                question_id=active["question_id"],
                answer_markdown="good",
                idempotency_key="blocking-attempt",
            )
            self.assertTrue(gateway.started.wait(timeout=5))

            unrelated = app.create_deck(title="Unrelated Deck", idempotency_key="unrelated-deck")["deck"]

            self.assertEqual(unrelated["title"], "Unrelated Deck")
            self.assertFalse(pending.done())
            gateway.release.set()
            pending.result(timeout=5)

    # Ensures answer reveal is tracked separately from queue advancement.
    def test_show_answer_reveals_reference_without_advancing_queue(self):
        # Seed one question and reveal its answer through the backend.
        deck = self.app.create_deck(title="Reveal Deck", idempotency_key="reveal-deck")["deck"]
        self.create_concept_with_question(
            deck_id=deck["deck_id"],
            title="Reveal Concept",
            markdown="Reveal body",
            idempotency_key="reveal-concept",
        )
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="reveal-session")["session"]
        active = session["active_item"]

        revealed = self.app.show_answer(session_id=session["session_id"], idempotency_key="reveal-answer")["session"]

        self.assertEqual(revealed["active_item"]["presentation_id"], active["presentation_id"])
        self.assertTrue(revealed["active_item"]["answer_revealed"])
        self.assertIn("hidden_reference_answer", revealed["active_item"])
        self.assertTrue(revealed["queue_counts"]["has_current"])

    # Ensures manual Anki-style rating schedules immediately and opens the next question.
    def test_manual_rating_schedules_and_advances_without_evaluator(self):
        # Seed two questions so rating the first can advance to the second.
        deck = self.app.create_deck(title="Manual Deck", idempotency_key="manual-deck")["deck"]
        for index in range(2):
            self.create_concept_with_question(
                deck_id=deck["deck_id"],
                title=f"Manual Concept {index + 1}",
                markdown=f"Manual body {index + 1}",
                idempotency_key=f"manual-concept-{index + 1}",
            )
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="manual-session")["session"]
        first = session["active_item"]

        rated = self.app.rate_focused_presentation(
            session_id=session["session_id"],
            label="Good",
            idempotency_key="manual-rating",
        )

        self.assertEqual(rated["assessment"]["scheduling_signal"]["label"], "Good")
        self.assertEqual(self.app.store.one("SELECT COUNT(*) AS count FROM review_attempts")["count"], 1)
        self.assertEqual(self.app.store.one("SELECT COUNT(*) AS count FROM assessments")["count"], 1)
        self.assertEqual(self.app.store.one("SELECT COUNT(*) AS count FROM schedule_decisions")["count"], 1)
        self.assertNotEqual(rated["session"]["active_item"]["question_id"], first["question_id"])
        first_presentation = self.app.store.one(
            "SELECT * FROM review_presentations WHERE presentation_id = ?",
            (first["presentation_id"],),
        )
        self.assertEqual(first_presentation["status"], "manual_rated")

    # Ensures Next opens another presentation while the earlier chat remains focusable.
    def test_next_and_focus_are_separate_from_current_queue_cursor(self):
        # Seed two questions and open both without rating the first.
        deck = self.app.create_deck(title="Focus Deck", idempotency_key="focus-deck")["deck"]
        for index in range(2):
            self.create_concept_with_question(
                deck_id=deck["deck_id"],
                title=f"Focus Concept {index + 1}",
                markdown=f"Focus body {index + 1}",
                idempotency_key=f"focus-concept-{index + 1}",
            )
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="focus-session")["session"]
        first = session["active_item"]

        advanced = self.app.advance_session(session_id=session["session_id"], idempotency_key="focus-next")["session"]
        second = advanced["active_item"]

        self.assertNotEqual(second["presentation_id"], first["presentation_id"])
        self.assertEqual(len(advanced["presentations"]), 2)

        refocused = self.app.focus_presentation(
            session_id=session["session_id"],
            presentation_id=first["presentation_id"],
            idempotency_key="focus-first",
        )["session"]

        self.assertEqual(refocused["active_item"]["presentation_id"], first["presentation_id"])
        self.assertEqual(refocused["queue_state"]["current"]["question_id"], second["question_id"])

    # Ensures tutor discussions are evaluated only when the session is closed.
    def test_stop_evaluates_tutor_interaction_for_focused_question(self):
        # Start a tutor chat from the focused question without manually rating it.
        deck = self.app.create_deck(title="Tutor Eval Deck", idempotency_key="tutor-eval-deck")["deck"]
        self.create_concept_with_question(
            deck_id=deck["deck_id"],
            title="Tutor Eval Concept",
            markdown="Tutor eval body",
            idempotency_key="tutor-eval-concept",
        )
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="tutor-eval-session")["session"]
        presentation_id = session["active_item"]["presentation_id"]

        list(self.app.tutor_stream(session_id=session["session_id"], message="good", idempotency_key="tutor-eval-chat"))

        self.assertEqual(self.app.store.one("SELECT COUNT(*) AS count FROM review_attempts")["count"], 0)
        self.assertEqual(self.app.store.one("SELECT COUNT(*) AS count FROM assessments")["count"], 0)

        # Finishing grades the tutor-only discussion immediately -- no separate worker pass needed.
        self.app.finish_session(session_id=session["session_id"], idempotency_key="tutor-eval-stop")

        self.assertEqual(self.app.store.one("SELECT COUNT(*) AS count FROM review_attempts")["count"], 1)
        self.assertEqual(self.app.store.one("SELECT COUNT(*) AS count FROM assessments")["count"], 1)
        self.assertEqual(self.app.store.one("SELECT COUNT(*) AS count FROM schedule_decisions")["count"], 1)
        presentation = self.app.store.one(
            "SELECT * FROM review_presentations WHERE presentation_id = ?",
            (presentation_id,),
        )
        self.assertEqual(presentation["status"], "assessed")

    # Ensures tutor jobs keep running after the caller stops following the stream.
    def test_background_tutor_jobs_run_across_focus_changes(self):
        # Hold tutor generation open so the session can move to a second question meanwhile.
        gateway = ControlledTutorGateway()
        app = self.sandbox.app(gateway, "async-tutor")
        deck = app.create_deck(title="Async Tutor Deck", idempotency_key="async-tutor-deck")["deck"]
        for index in range(2):
            self.create_concept_with_question(
                app,
                deck_id=deck["deck_id"],
                title=f"Async Tutor Concept {index + 1}",
                markdown=f"Async tutor body {index + 1}",
                idempotency_key=f"async-tutor-concept-{index + 1}",
            )
        session = app.start_session(deck_id=deck["deck_id"], idempotency_key="async-tutor-session")["session"]
        first = session["active_item"]

        # Creating the first stream launches a background job even if the caller does not consume it.
        first_stream = app.tutor_stream(
            session_id=session["session_id"],
            message="first answer",
            idempotency_key="async-tutor-first",
        )
        gateway.wait_started(1)
        refreshed = app.get_session(session["session_id"])["session"]
        self.assertEqual(refreshed["active_item"]["tutor_state"], "running")

        # The user can advance/focus a different question and start a second tutor job in parallel.
        advanced = app.advance_session(session_id=session["session_id"], idempotency_key="async-tutor-next")["session"]
        second = advanced["active_item"]
        second_stream = app.tutor_stream(
            session_id=session["session_id"],
            message="second answer",
            idempotency_key="async-tutor-second",
        )
        gateway.wait_started(2)
        self.assertNotEqual(first["presentation_id"], second["presentation_id"])
        self.assertEqual(app.store.one("SELECT COUNT(*) AS count FROM tutor_jobs WHERE status = 'running'")["count"], 2)

        # Releasing the fake model lets both jobs finish and persist their own assistant messages.
        gateway.release.set()
        list(first_stream)
        list(second_stream)

        completed = app.get_session(session["session_id"])["session"]
        presentations = {item["presentation_id"]: item for item in completed["presentations"]}
        self.assertEqual(presentations[first["presentation_id"]]["tutor_state"], "completed")
        self.assertEqual(presentations[second["presentation_id"]]["tutor_state"], "completed")
        self.assertEqual(app.store.one("SELECT COUNT(*) AS count FROM tutor_jobs WHERE status = 'completed'")["count"], 2)
        self.assertEqual(app.store.one("SELECT COUNT(*) AS count FROM tutor_messages")["count"], 4)

    # Ensures closing a session waits for in-flight tutor jobs before evaluator handoff.
    def test_stop_waits_for_running_tutor_job_before_evaluating(self):
        # Hold the tutor open, then stop from another thread to prove close waits for completion.
        gateway = ControlledTutorGateway()
        app = self.sandbox.app(gateway, "stop-waits-tutor")
        deck = app.create_deck(title="Stop Waits Deck", idempotency_key="stop-waits-deck")["deck"]
        self.create_concept_with_question(
            app,
            deck_id=deck["deck_id"],
            title="Stop Waits Concept",
            markdown="Stop waits body",
            idempotency_key="stop-waits-concept",
        )
        session = app.start_session(deck_id=deck["deck_id"], idempotency_key="stop-waits-session")["session"]
        stream = app.tutor_stream(
            session_id=session["session_id"],
            message="wait for me",
            idempotency_key="stop-waits-chat",
        )
        gateway.wait_started(1)

        with ThreadPoolExecutor(max_workers=1) as executor:
            pending_stop = executor.submit(
                app.finish_session,
                session_id=session["session_id"],
                idempotency_key="stop-waits-stop",
            )
            self.assertFalse(pending_stop.done())
            gateway.release.set()
            list(stream)
            pending_stop.result(timeout=5)

        # Finishing waits for the in-flight tutor job, then grades the complete transcript
        # immediately -- no separate worker pass needed.
        self.assertEqual(app.store.one("SELECT COUNT(*) AS count FROM review_attempts")["count"], 1)
        attempt = app.store.one("SELECT * FROM review_attempts")
        self.assertIn("wait for me", attempt["answer_markdown"])
        self.assertEqual(app.store.one("SELECT COUNT(*) AS count FROM assessments")["count"], 1)

    def test_a_failed_tutor_job_does_not_block_stopping_the_session_forever(self):
        # A tutor reply that failed (e.g. a transient model-gateway outage) is a settled, closed
        # job, not an open one -- it must never permanently strand the session as un-closeable.
        app = self.sandbox.app(FailingTutorGateway(), "failed-tutor-close")
        deck = app.create_deck(title="Failed Tutor Deck", idempotency_key="failed-tutor-deck")["deck"]
        self.create_concept_with_question(
            app,
            deck_id=deck["deck_id"],
            title="Failed Tutor Concept",
            markdown="Failed tutor body",
            idempotency_key="failed-tutor-concept",
        )
        session = app.start_session(deck_id=deck["deck_id"], idempotency_key="failed-tutor-session")["session"]
        events = list(
            app.tutor_stream(
                session_id=session["session_id"],
                message="this will fail",
                idempotency_key="failed-tutor-chat",
            )
        )
        self.assertEqual(events[-1]["type"], "error")
        self.assertEqual(
            app.store.one("SELECT status FROM tutor_jobs WHERE session_id = ?", (session["session_id"],))["status"],
            "failed",
        )
        stopped = app.finish_session(session_id=session["session_id"], idempotency_key="failed-tutor-stop")
        self.assertEqual(stopped["session"]["status"], "completed")

    # Ensures same-concept tutor history is made available as compact tutor memory.
    def test_tutor_receives_prior_same_concept_history_summary(self):
        # Discuss a concept once, then stop so the next session opens a fresh presentation for it.
        gateway = ControlledTutorGateway()
        app = self.sandbox.app(gateway, "tutor-memory")
        deck = app.create_deck(title="Tutor Memory Deck", idempotency_key="tutor-memory-deck")["deck"]
        self.create_concept_with_question(
            app,
            deck_id=deck["deck_id"],
            title="Tutor Memory Concept",
            markdown="Tutor memory body",
            idempotency_key="tutor-memory-concept",
        )
        first_session = app.start_session(deck_id=deck["deck_id"], idempotency_key="tutor-memory-session-1")["session"]
        first_stream = app.tutor_stream(
            session_id=first_session["session_id"],
            message="first memory message",
            idempotency_key="tutor-memory-first",
        )
        gateway.wait_started(1)
        gateway.release.set()
        list(first_stream)
        # Finishing grades the discussion immediately, producing a real schedule decision.
        app.finish_session(session_id=first_session["session_id"], idempotency_key="tutor-memory-stop")

        # The next tutor call for the same concept should receive a compact summary of prior discussion.
        gateway.release.clear()
        due = app.store.one("SELECT MAX(next_due_at) AS due FROM schedule_decisions")["due"]
        with patch("services.trainer.app.clock.now", return_value=due):
            second_session = app.start_session(deck_id=deck["deck_id"], idempotency_key="tutor-memory-session-2")["session"]
        second_stream = app.tutor_stream(
            session_id=second_session["session_id"],
            message="second memory message",
            idempotency_key="tutor-memory-second",
        )
        gateway.wait_started(2)
        history_summary = _message_value(gateway.calls[-1], "concept_history_summary")

        gateway.release.set()
        list(second_stream)

        self.assertIn("1 prior user messages", history_summary)
        self.assertIn("1 prior tutor messages", history_summary)
        self.assertIn("Async tutor response for tutor-memory-first", history_summary)

    # The deterministic gateway (unlike this file's StubModelGateway) emits a GRADE: prefix, so it
    # is the one gateway here that can exercise the tutor's live-grading extraction end to end.
    def test_tutor_live_grade_recorded_and_visible_without_leaking_into_chat_text(self):
        app = self.sandbox.app(DeterministicModelGateway(), "tutor-grade")
        deck = app.create_deck(title="Tutor Grade Deck", idempotency_key="tutor-grade-deck")["deck"]
        self.create_concept_with_question(
            app,
            deck_id=deck["deck_id"],
            title="Tutor Grade Concept",
            markdown="Tutor grade body",
            idempotency_key="tutor-grade-concept",
        )
        session = app.start_session(deck_id=deck["deck_id"], idempotency_key="tutor-grade-session")["session"]
        presentation_id = session["active_item"]["presentation_id"]

        list(
            app.tutor_stream(
                session_id=session["session_id"],
                message="I know this one",
                idempotency_key="tutor-grade-turn",
            )
        )

        refreshed = app.get_session(session["session_id"])["session"]
        active = refreshed["active_item"]
        self.assertEqual(active["presentation_id"], presentation_id)
        self.assertIsNotNone(active["live_grade"])
        self.assertEqual(active["live_grade"]["label"], "Good")
        for message in active["messages"]:
            self.assertNotIn("GRADE:", message["content"])

        grade_row = app.store.one("SELECT * FROM tutor_grades WHERE presentation_id = ?", (presentation_id,))
        self.assertIsNotNone(grade_row)
        self.assertEqual(grade_row["rating"], 3)
        self.assertEqual(grade_row["label"], "Good")

        # A changed rating on the next turn should append a new row rather than replacing the old one.
        list(
            app.tutor_stream(
                session_id=session["session_id"],
                message="actually this is hard for me",
                idempotency_key="tutor-grade-turn-2",
            )
        )
        grade_rows = app.store.all(
            "SELECT * FROM tutor_grades WHERE presentation_id = ? ORDER BY created_at", (presentation_id,)
        )
        self.assertEqual([row["label"] for row in grade_rows], ["Good", "Hard"])

    # A live "Again" grade should behave like a manual Again for same-session queue progression
    # (re-enqueue as a retry) but must NOT trigger any scheduler call -- that's deferred to the
    # async evaluator batch. And once re-presented, the new presentation must start unlabeled.
    def test_tutor_live_again_grade_requeues_without_scheduling_and_clears_label_on_retry(self):
        app = self.sandbox.app(DeterministicModelGateway(), "tutor-live-again")
        deck = app.create_deck(title="Tutor Live Again Deck", idempotency_key="tutor-live-again-deck")["deck"]
        self.create_concept_with_question(
            app,
            deck_id=deck["deck_id"],
            title="Tutor Live Again Concept",
            markdown="Tutor live again body",
            idempotency_key="tutor-live-again-concept",
        )
        session = app.start_session(deck_id=deck["deck_id"], idempotency_key="tutor-live-again-session")["session"]
        first_presentation_id = session["active_item"]["presentation_id"]

        list(
            app.tutor_stream(
                session_id=session["session_id"],
                message="I got this wrong",
                idempotency_key="tutor-live-again-turn",
            )
        )
        refreshed = app.get_session(session["session_id"])["session"]
        self.assertEqual(refreshed["active_item"]["live_grade"]["label"], "Again")

        # Clicking Next (advance_session) should re-enqueue the item as a retry without scheduling.
        advanced = app.advance_session(session_id=session["session_id"], idempotency_key="tutor-live-again-next")[
            "session"
        ]
        self.assertEqual(count_rows(app, "review_attempts"), 0)
        self.assertEqual(count_rows(app, "assessments"), 0)
        self.assertEqual(count_rows(app, "schedule_decisions"), 0)

        # With no other ordinary work left, the retry resurfaces immediately as a new presentation.
        second = advanced["active_item"]
        self.assertEqual(second["question_id"], session["active_item"]["question_id"])
        self.assertNotEqual(second["presentation_id"], first_presentation_id)
        self.assertIsNone(second["live_grade"])

    # Decision 4's core invariant: multiple tutor-only presentations of ONE concept in ONE session
    # fold into exactly one holistic attempt/assessment/decision, not one per presentation. Also
    # covers the other explicitly-planned case: an "Again" holistic outcome sets a durable retry
    # marker that resurfaces in the next session, the same way a manual Again would.
    def test_evaluation_batch_folds_multiple_presentations_into_one_holistic_assessment(self):
        app = self.sandbox.app(DeterministicModelGateway(), "tutor-holistic")
        deck = app.create_deck(title="Tutor Holistic Deck", idempotency_key="tutor-holistic-deck")["deck"]
        self.create_concept_with_question(
            app,
            deck_id=deck["deck_id"],
            title="Tutor Holistic Concept",
            markdown="Tutor holistic body",
            idempotency_key="tutor-holistic-concept",
        )
        session = app.start_session(deck_id=deck["deck_id"], idempotency_key="tutor-holistic-session")["session"]
        question_id = session["active_item"]["question_id"]
        first_presentation_id = session["active_item"]["presentation_id"]

        list(app.tutor_stream(session_id=session["session_id"], message="I got this wrong", idempotency_key="tutor-holistic-turn-1"))
        advanced = app.advance_session(session_id=session["session_id"], idempotency_key="tutor-holistic-next")["session"]
        second_presentation_id = advanced["active_item"]["presentation_id"]
        self.assertNotEqual(second_presentation_id, first_presentation_id)

        list(app.tutor_stream(session_id=session["session_id"], message="still not sure", idempotency_key="tutor-holistic-turn-2"))

        # Nothing is scheduled yet -- finishing is what grades the discussion.
        self.assertEqual(count_rows(app, "review_attempts"), 0)
        self.assertEqual(count_rows(app, "assessments"), 0)
        self.assertEqual(count_rows(app, "schedule_decisions"), 0)

        app.finish_session(session_id=session["session_id"], idempotency_key="tutor-holistic-stop")

        # Exactly ONE holistic attempt/assessment/decision for the concept, covering both presentations.
        self.assertEqual(count_rows(app, "review_attempts"), 1)
        self.assertEqual(count_rows(app, "assessments"), 1)
        self.assertEqual(count_rows(app, "schedule_decisions"), 1)
        attempt = app.store.one("SELECT * FROM review_attempts")
        self.assertIn("I got this wrong", attempt["answer_markdown"])
        self.assertIn("still not sure", attempt["answer_markdown"])
        linked_presentations = {
            row["presentation_id"]
            for row in app.store.all(
                "SELECT presentation_id FROM review_attempt_presentations WHERE attempt_id = ?",
                (attempt["attempt_id"],),
            )
        }
        self.assertEqual(linked_presentations, {first_presentation_id, second_presentation_id})

        # The concatenated transcript still contains "wrong", so the stub evaluator's holistic
        # verdict is Again -- exercising the durable-retry path a synchronous Again would also take.
        assessment = app.store.one("SELECT * FROM assessments")
        self.assertEqual(loads(assessment["scheduling_signal_json"])["label"], "Again")
        durable_retry = app.store.one(
            "SELECT retry_enqueued_at FROM prepared_questions WHERE question_id = ?", (question_id,)
        )
        self.assertIsNotNone(durable_retry["retry_enqueued_at"])

        resumed = app.start_session(deck_id=deck["deck_id"], idempotency_key="tutor-holistic-resume")["session"]
        self.assertEqual(resumed["active_item"]["source"], "retry")
        self.assertEqual(resumed["active_item"]["question_id"], question_id)
        self.assertIsNone(resumed["active_item"]["live_grade"])

    # A concept only ever tentatively "resolved" via a live tutor grade (never manually rated, never
    # actually scheduled) must still be picked up and really graded -- with regeneration queued
    # immediately -- when the session finishes, even though Next already cleared it from the queue.
    def test_generation_batch_excludes_then_includes_pending_tutor_evaluated_concept(self):
        app = self.sandbox.app(DeterministicModelGateway(), "tutor-batch-race")
        deck = app.create_deck(title="Tutor Batch Race Deck", idempotency_key="tutor-batch-race-deck")["deck"]
        self.create_concept_with_question(
            app,
            deck_id=deck["deck_id"],
            title="Tutor Batch Race Concept",
            markdown="Tutor batch race body",
            idempotency_key="tutor-batch-race-concept",
        )
        session = app.start_session(deck_id=deck["deck_id"], idempotency_key="tutor-batch-race-session")["session"]
        concept_id = session["active_item"]["concept_id"]

        list(app.tutor_stream(session_id=session["session_id"], message="I understand this concept", idempotency_key="tutor-batch-race-turn"))
        refreshed = app.get_session(session["session_id"])["session"]
        self.assertEqual(refreshed["active_item"]["live_grade"]["label"], "Good")
        # A "Good" live grade only tentatively clears the queue cursor -- it is not yet a real
        # schedule decision (no assessment/attempt exists), so the queue is empty but nothing is
        # actually graded until the session finishes.
        app.advance_session(session_id=session["session_id"], idempotency_key="tutor-batch-race-next")
        self.assertEqual(count_rows(app, "assessments"), 0)

        app.finish_session(session_id=session["session_id"], idempotency_key="tutor-batch-race-complete")
        self.assertEqual(count_rows(app, "assessments"), 1)
        pending_concept = app.store.one(
            "SELECT * FROM generation_batch_concepts WHERE batch_id = ? AND concept_id = ?",
            (REPLACEMENT_GENERATION_BATCH_ID, concept_id),
        )
        self.assertEqual(pending_concept["status"], "pending")

        app.process_generation_batches()
        active_count = app.store.one(
            """
            SELECT COUNT(*) AS count FROM prepared_questions q
            JOIN concepts c ON c.concept_id = q.concept_id
            WHERE c.deck_id = ? AND q.state = 'active'
            """,
            (deck["deck_id"],),
        )["count"]
        self.assertEqual(active_count, 1)

    # Regression (now structural rather than a race): finishing mid-conversation, before the user
    # ever clicked Next past a tutor-driven retry, must not leave a stale retry_enqueued_at marker
    # if the concept actually resolves to a non-Again label. Grading now happens before
    # _mark_unresolved_retries runs (not after, as the old stop-then-async-evaluate order did), so
    # there is nothing for the non-Again outcome to race against or need to clear.
    def test_holistic_non_again_outcome_clears_stale_retry_marker_from_unresolved_stop(self):
        app = self.sandbox.app(ForceLabelEvaluatorGateway("Good", 3), "stale-retry-clear")
        deck = app.create_deck(title="Stale Retry Deck", idempotency_key="stale-retry-deck")["deck"]
        self.create_concept_with_question(
            app,
            deck_id=deck["deck_id"],
            title="Stale Retry Concept",
            markdown="Stale retry body",
            idempotency_key="stale-retry-concept",
        )
        session = app.start_session(deck_id=deck["deck_id"], idempotency_key="stale-retry-session")["session"]
        question_id = session["active_item"]["question_id"]

        # Turn 1: live grade Again -> Next re-enqueues it as a retry.
        list(app.tutor_stream(session_id=session["session_id"], message="I got this wrong", idempotency_key="stale-retry-t1"))
        app.advance_session(session_id=session["session_id"], idempotency_key="stale-retry-next")

        # Turn 2 on the retry: live grade would be Good, but we deliberately never click Next
        # again -- the user just finishes mid-conversation, so the queue still thinks it's unresolved.
        list(app.tutor_stream(session_id=session["session_id"], message="yes I understand now", idempotency_key="stale-retry-t2"))
        app.finish_session(session_id=session["session_id"], idempotency_key="stale-retry-stop")

        assessment = app.store.one("SELECT scheduling_signal_json FROM assessments WHERE question_id = ?", (question_id,))
        self.assertEqual(loads(assessment["scheduling_signal_json"])["label"], "Good")
        cleared = app.store.one("SELECT retry_enqueued_at FROM prepared_questions WHERE question_id = ?", (question_id,))
        self.assertIsNone(cleared["retry_enqueued_at"])

        # A brand-new session for the deck must not treat this as an immediately-eligible retry.
        new_session = app.start_session(deck_id=deck["deck_id"], idempotency_key="stale-retry-session-2")["session"]
        self.assertIsNone(new_session.get("active_item"))

    # Regression: manual ratings used to count against the same quota as real evaluator notes,
    # so a run of manual retries could push every real diagnosis out of the window the generator
    # and live tutor rely on. Manual rows are still interleaved chronologically (their rating label
    # is real signal) but must not shrink how many real evaluator notes come back.
    def test_manual_ratings_interleave_without_shrinking_the_evaluator_note_quota(self):
        app = self.sandbox.app(ForceLabelEvaluatorGateway("Again", 1), "notes-quota")
        deck = app.create_deck(title="Notes Quota Deck", idempotency_key="notes-quota-deck")["deck"]
        concept = self.create_concept_with_question(
            app,
            deck_id=deck["deck_id"],
            title="Notes Quota Concept",
            markdown="Notes quota body",
            idempotency_key="notes-quota-concept",
        )["concept"]

        # Oldest -> newest: E(excluded), M(excluded), E, M, E, M, E, E, E(newest). Six evaluator
        # notes exist in total but only the five most recent should count; the two rounds older
        # than the fifth-most-recent evaluator note (the oldest E and the M right after it) must
        # fall out of the window entirely, exactly like an evaluator note that far back would.
        rounds = ["evaluator", "manual", "evaluator", "manual", "evaluator", "manual", "evaluator", "evaluator", "evaluator"]
        for index, mode in enumerate(rounds, start=1):
            timestamp = f"2026-01-01T00:00:{index:02d}Z"
            with patch("services.trainer.app.clock.now", return_value=timestamp), patch(
                "services.trainer.evaluator.utc_now_iso", return_value=timestamp
            ):
                session = app.start_session(deck_id=deck["deck_id"], idempotency_key=f"notes-quota-session-{index}")[
                    "session"
                ]
                if mode == "manual":
                    app.rate_focused_presentation(
                        session_id=session["session_id"], label="Again", idempotency_key=f"notes-quota-rate-{index}"
                    )
                else:
                    presentation_id = session["active_item"]["presentation_id"]
                    list(
                        app.tutor_stream(
                            session_id=session["session_id"],
                            message="notes quota round",
                            idempotency_key=f"notes-quota-chat-{index}",
                        )
                    )
                    app.finish_presentation(
                        session_id=session["session_id"],
                        presentation_id=presentation_id,
                        idempotency_key=f"notes-quota-finish-{index}",
                    )
                app.finish_session(session_id=session["session_id"], idempotency_key=f"notes-quota-close-{index}")

        self.assertEqual(count_rows(app, "assessments"), 9)
        notes = app._concept_evaluator_notes(concept["concept_id"])
        # Manual notes carry the fixed placeholder diagnosis; evaluator notes carry the forced one.
        manual_diagnosis = {
            "demonstrated": ["user supplied a manual recall rating"],
            "gaps": ["user marked the prompt for retry"],
            "next_focus": "retry this prompt",
        }
        evaluator_diagnosis = {"demonstrated": [], "gaps": [], "next_focus": ""}
        self.assertEqual(len(notes), 7)
        self.assertEqual(sum(1 for n in notes if n["diagnosis"] == evaluator_diagnosis), 5)
        self.assertEqual(sum(1 for n in notes if n["diagnosis"] == manual_diagnosis), 2)
        newest_to_oldest_timestamps = [n["assessed_at"] for n in notes]
        self.assertEqual(sorted(newest_to_oldest_timestamps, reverse=True), newest_to_oldest_timestamps)
        self.assertNotIn("2026-01-01T00:00:01Z", newest_to_oldest_timestamps)
        self.assertNotIn("2026-01-01T00:00:02Z", newest_to_oldest_timestamps)

    # Ensures evaluator failure leaves a retryable failed-attempt record.
    def test_failed_assessment_marks_attempt_and_retries_same_attempt(self):
        # Use a gateway that fails only the first evaluator call, after the attempt row exists.
        app = self.sandbox.app(FailingOnceEvaluatorGateway(), "failed-assessment")
        deck = app.create_deck(title="Failure Deck", idempotency_key="failed-deck")["deck"]
        self.create_concept_with_question(
            app,
            deck_id=deck["deck_id"],
            title="Failure Concept",
            markdown="Failure body",
            idempotency_key="failed-concept",
        )
        session = app.start_session(deck_id=deck["deck_id"], idempotency_key="failed-session")["session"]
        active = session["active_item"]

        # The failed evaluator pass should mark the attempt accurately and leave the question current.
        with self.assertRaises(RuntimeError):
            app.submit_attempt(
                session_id=session["session_id"],
                concept_id=active["concept_id"],
                question_id=active["question_id"],
                answer_markdown="good",
                idempotency_key="failed-attempt",
            )
        attempts = app.store.all("SELECT * FROM review_attempts")
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0]["status"], "assessment_failed")
        self.assertEqual(app.store.one("SELECT COUNT(*) AS count FROM assessments")["count"], 0)
        self.assertEqual(
            app.get_session(session["session_id"])["session"]["active_item"]["question_id"],
            active["question_id"],
        )

        # Rebuilding from events should preserve the failed status for later recovery.
        app.rebuild_projection()
        rebuilt_attempt = app.store.one("SELECT * FROM review_attempts")
        self.assertEqual(rebuilt_attempt["status"], "assessment_failed")
        app.get_next(session["session_id"])

        # Retrying the same idempotency key should reuse the attempt and finish assessment/scheduling.
        recovered = app.submit_attempt(
            session_id=session["session_id"],
            concept_id=active["concept_id"],
            question_id=active["question_id"],
            answer_markdown="good",
            idempotency_key="failed-attempt",
        )
        self.assertEqual(recovered["attempt"]["attempt_id"], attempts[0]["attempt_id"])
        self.assertEqual(app.store.one("SELECT COUNT(*) AS count FROM review_attempts")["count"], 1)
        self.assertEqual(app.store.one("SELECT COUNT(*) AS count FROM assessments")["count"], 1)
        self.assertEqual(app.store.one("SELECT COUNT(*) AS count FROM schedule_decisions")["count"], 1)
        self.assertEqual(app.store.one("SELECT status FROM review_attempts")["status"], "assessed")

    # Finish Concept grades a chat discussion immediately and queues its replacement right away.
    def test_finish_presentation_grades_chat_and_queues_immediate_regeneration(self):
        deck = self.app.create_deck(title="Finish Concept Deck", idempotency_key="finish-concept-deck")["deck"]
        self.create_concept_with_question(
            deck_id=deck["deck_id"], title="Finish Concept", markdown="Finish body", idempotency_key="finish-concept"
        )
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="finish-concept-session")["session"]
        presentation_id = session["active_item"]["presentation_id"]
        concept_id = session["active_item"]["concept_id"]

        list(self.app.tutor_stream(session_id=session["session_id"], message="I nailed it", idempotency_key="finish-concept-chat"))
        result = self.app.finish_presentation(
            session_id=session["session_id"], presentation_id=presentation_id, idempotency_key="finish-concept-finish"
        )
        self.assertEqual(result["verdict"], "graded")
        self.assertEqual(result["label"], "Good")
        self.assertEqual(self.count_table("review_attempts"), 1)
        self.assertEqual(self.count_table("assessments"), 1)
        self.assertEqual(self.count_table("schedule_decisions"), 1)
        pending = self.app.store.one(
            "SELECT * FROM generation_batch_concepts WHERE batch_id = ? AND concept_id = ?",
            (REPLACEMENT_GENERATION_BATCH_ID, concept_id),
        )
        self.assertEqual(pending["status"], "pending")
        presentation = self.app.store.one(
            "SELECT status FROM review_presentations WHERE presentation_id = ?", (presentation_id,)
        )
        self.assertEqual(presentation["status"], "assessed")

    # An attachment the learner discussed with the tutor must reach the evaluator as reference
    # material when grading -- not be silently dropped, which is what happened before this test
    # (Evaluator.assess never received an `attachments` kwarg at all).
    def test_finish_presentation_passes_discussed_attachment_to_evaluator(self):
        gateway = AttachmentCapturingEvaluatorGateway()
        app = self.sandbox.app(gateway, "evaluator-attachments")
        deck = app.create_deck(title="Attachment Deck", idempotency_key="attachment-deck")["deck"]
        self.create_concept_with_question(
            app=app, deck_id=deck["deck_id"], title="Attachment Concept", markdown="Attachment body",
            idempotency_key="attachment-concept",
        )
        session = app.start_session(deck_id=deck["deck_id"], idempotency_key="attachment-session")["session"]
        presentation_id = session["active_item"]["presentation_id"]

        pdf_bytes = base64.b64encode(b"%PDF-fake contents for a test").decode("ascii")
        list(
            app.tutor_stream(
                session_id=session["session_id"],
                message="here's the paper I'm basing my answer on",
                idempotency_key="attachment-chat",
                attachments=[{"media_type": "application/pdf", "data_base64": pdf_bytes, "filename": "paper.pdf"}],
            )
        )
        self.assertIsNone(gateway.last_evaluator_attachments)  # not graded yet

        app.finish_presentation(
            session_id=session["session_id"], presentation_id=presentation_id, idempotency_key="attachment-finish"
        )
        self.assertEqual(len(gateway.last_evaluator_attachments), 1)
        self.assertEqual(gateway.last_evaluator_attachments[0]["media_type"], "application/pdf")
        self.assertEqual(gateway.last_evaluator_attachments[0]["data_base64"], pdf_bytes)

    # The grader reads the chat's last 25 messages (EVALUATOR_HISTORY_WINDOW), not the whole of a
    # very long one: text and files older than that are left out, a file re-sent within the window
    # still reaches it (once, though it was sent twice), and so does a file next to it.
    def test_the_grader_sees_the_last_25_messages_of_a_long_chat(self):
        gateway = AttachmentCapturingEvaluatorGateway()
        app = self.sandbox.app(gateway, "evaluator-long-chat")
        deck = app.create_deck(title="Long Chat Deck", idempotency_key="long-deck")["deck"]
        self.create_concept_with_question(
            app=app, deck_id=deck["deck_id"], title="Long Chat Concept", markdown="Body", idempotency_key="long-concept",
        )
        session = app.start_session(deck_id=deck["deck_id"], idempotency_key="long-session")["session"]
        pdf = {"media_type": "application/pdf", "data_base64": base64.b64encode(b"%PDF-early").decode("ascii"), "filename": "early.pdf"}
        png = {"media_type": "image/png", "data_base64": base64.b64encode(b"\x89PNG-later").decode("ascii"), "filename": "later.png"}
        old = {"media_type": "image/png", "data_base64": base64.b64encode(b"\x89PNG-old").decode("ascii"), "filename": "old.png"}
        # 15 sends = 30 messages (each send is the learner's message plus the tutor's reply), so the
        # first two sends fall outside the last 25.
        sends = (
            [("the early paper", [pdf, old])]
            + [(f"follow-up {i}", []) for i in range(12)]
            + [("same paper again", [pdf]), ("a photo", [png])]
        )
        for index, (text, files) in enumerate(sends):
            list(app.tutor_stream(session_id=session["session_id"], message=text, idempotency_key=f"long-{index}", attachments=files))
        app.finish_presentation(
            session_id=session["session_id"], presentation_id=session["active_item"]["presentation_id"], idempotency_key="long-finish"
        )
        self.assertEqual([a["filename"] for a in gateway.last_evaluator_attachments], ["early.pdf", "later.png"])
        assistance = next(m["content"] for m in gateway.last_evaluator_messages if m["name"] == "assistance")
        self.assertNotIn("the early paper", assistance)
        self.assertNotIn("follow-up 0", assistance)
        self.assertIn("follow-up 2", assistance)
        self.assertIn("same paper again", assistance)
        self.assertEqual(len(assistance.splitlines()), 25)

    # An Again verdict from chat requeues the same question as a retry -- no regeneration.
    def test_finish_presentation_again_requeues_without_regeneration(self):
        deck = self.app.create_deck(title="Finish Again Deck", idempotency_key="finish-again-deck")["deck"]
        self.create_concept_with_question(
            deck_id=deck["deck_id"], title="Finish Again", markdown="Finish again body", idempotency_key="finish-again-concept"
        )
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="finish-again-session")["session"]
        presentation_id = session["active_item"]["presentation_id"]
        concept_id = session["active_item"]["concept_id"]
        question_id = session["active_item"]["question_id"]

        list(self.app.tutor_stream(session_id=session["session_id"], message="I got this wrong", idempotency_key="finish-again-chat"))
        result = self.app.finish_presentation(
            session_id=session["session_id"], presentation_id=presentation_id, idempotency_key="finish-again-finish"
        )
        self.assertEqual(result["label"], "Again")
        self.assertIsNone(
            self.app.store.one(
                "SELECT * FROM generation_batch_concepts WHERE batch_id = ? AND concept_id = ?",
                (REPLACEMENT_GENERATION_BATCH_ID, concept_id),
            )
        )
        refreshed = self.app.get_session(session["session_id"])["session"]
        self.assertEqual(refreshed["active_item"]["question_id"], question_id)
        self.assertEqual(refreshed["active_item"]["source"], "retry")

    # A clearly incomplete/interrupted last reply must not be treated as a failed answer: no
    # assessment, no schedule change -- the concept is left exactly as if never presented this time.
    def test_finish_presentation_ungraded_when_last_reply_is_empty_leaves_schedule_untouched(self):
        deck = self.app.create_deck(title="Ungraded Deck", idempotency_key="ungraded-deck")["deck"]
        self.create_concept_with_question(
            deck_id=deck["deck_id"], title="Ungraded Concept", markdown="Ungraded body", idempotency_key="ungraded-concept"
        )
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="ungraded-session")["session"]
        question_id = session["active_item"]["question_id"]
        presentation_id = session["active_item"]["presentation_id"]

        list(self.app.tutor_stream(session_id=session["session_id"], message="  ", idempotency_key="ungraded-chat"))
        result = self.app.finish_presentation(
            session_id=session["session_id"], presentation_id=presentation_id, idempotency_key="ungraded-finish"
        )
        self.assertEqual(result["verdict"], "ungraded")
        self.assertIsNone(result["label"])
        self.assertEqual(self.count_table("assessments"), 0)
        self.assertEqual(self.count_table("schedule_decisions"), 0)
        active = self.app.store.one(
            "SELECT * FROM prepared_questions WHERE question_id = ? AND state = 'active'", (question_id,)
        )
        self.assertIsNotNone(active)
        presentation = self.app.store.one(
            "SELECT status FROM review_presentations WHERE presentation_id = ?", (presentation_id,)
        )
        self.assertEqual(presentation["status"], "assessed")
        resumed = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="ungraded-session-2")["session"]
        self.assertEqual(resumed["active_item"]["question_id"], question_id)

    # Concepts never opened or rated this session must be left entirely alone by Finish Session.
    def test_finish_session_leaves_untouched_concepts_alone(self):
        deck = self.app.create_deck(title="Untouched Deck", idempotency_key="untouched-deck")["deck"]
        for index in range(2):
            self.create_concept_with_question(
                deck_id=deck["deck_id"],
                title=f"Untouched {index + 1}",
                markdown=f"Untouched body {index + 1}",
                idempotency_key=f"untouched-concept-{index + 1}",
            )
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="untouched-session")["session"]
        result = self.app.finish_session(session_id=session["session_id"], idempotency_key="untouched-finish")
        self.assertEqual(result["session"]["status"], "completed")
        self.assertEqual(self.count_table("review_attempts"), 0)
        self.assertEqual(self.count_table("assessments"), 0)
        self.assertEqual(self.active_question_count(deck["deck_id"]), 2)
        resumed = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="untouched-session-2")["session"]
        self.assertIsNotNone(resumed["active_item"])

    # Finish Concept refuses a presentation with nothing to grade from (never chatted, never rated).
    def test_finish_presentation_requires_chat_content(self):
        deck = self.app.create_deck(title="Nothing To Grade Deck", idempotency_key="nothing-deck")["deck"]
        self.create_concept_with_question(
            deck_id=deck["deck_id"], title="Nothing Concept", markdown="Nothing body", idempotency_key="nothing-concept"
        )
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="nothing-session")["session"]
        presentation_id = session["active_item"]["presentation_id"]
        with self.assertRaisesRegex(AppError, "Nothing to grade"):
            self.app.finish_presentation(
                session_id=session["session_id"], presentation_id=presentation_id, idempotency_key="nothing-finish"
            )

    # A manual rating button click must also queue regeneration immediately, not deferred to close.
    def test_manual_rating_queues_regeneration_immediately(self):
        deck = self.app.create_deck(title="Immediate Regen Deck", idempotency_key="immediate-regen-deck")["deck"]
        concept = self.create_concept_with_question(
            deck_id=deck["deck_id"],
            title="Immediate Regen",
            markdown="Immediate regen body",
            idempotency_key="immediate-regen-concept",
        )["concept"]
        session = self.app.start_session(deck_id=deck["deck_id"], idempotency_key="immediate-regen-session")["session"]
        self.app.rate_focused_presentation(
            session_id=session["session_id"], label="Good", idempotency_key="immediate-regen-rate"
        )
        pending = self.app.store.one(
            "SELECT * FROM generation_batch_concepts WHERE batch_id = ? AND concept_id = ?",
            (REPLACEMENT_GENERATION_BATCH_ID, concept["concept_id"]),
        )
        self.assertEqual(pending["status"], "pending")


if __name__ == "__main__":
    unittest.main()
