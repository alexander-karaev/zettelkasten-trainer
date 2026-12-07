import http.client
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from services.api import server as api_server
from tests.sandbox import TestSandbox
from tests.test_e2e import StubModelGateway


class QuietTrainerRequestHandler(api_server.TrainerRequestHandler):
    def log_message(self, fmt, *args):
        pass


class ApiIdempotencyTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()
        self.app = self.sandbox.app(StubModelGateway())
        api_server.APP = self.app
        self.server = api_server.ThreadingHTTPServer(("127.0.0.1", 0), QuietTrainerRequestHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host, self.port = self.server.server_address

    def tearDown(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()
        api_server.APP = None
        self.sandbox.cleanup()

    # Ensures replayed browser mutations return saved responses instead of duplicating rows.
    def test_replayed_json_mutations_keep_single_backend_effect(self):
        # A deck creation retry should return the original deck.
        deck_status, deck = self.post_json("/api/decks", {"title": "HTTP Deck", "idempotency_key": "http-deck"})
        repeat_deck_status, repeat_deck = self.post_json(
            "/api/decks",
            {"title": "HTTP Deck", "idempotency_key": "http-deck"},
        )
        self.assertEqual((deck_status, repeat_deck_status), (201, 201))
        self.assertEqual(repeat_deck["deck"]["deck_id"], deck["deck"]["deck_id"])
        self.assertEqual(self.count("decks"), 1)

        # Empty deck deletion retries should keep one delete effect.
        empty_status, empty = self.post_json("/api/decks", {"title": "Empty", "idempotency_key": "http-empty-deck"})
        delete_status, deleted = self.request_json(
            "DELETE",
            f"/api/decks/{empty['deck']['deck_id']}",
            {"idempotency_key": "http-delete-empty"},
        )
        repeat_delete_status, repeat_deleted = self.request_json(
            "DELETE",
            f"/api/decks/{empty['deck']['deck_id']}",
            {"idempotency_key": "http-delete-empty"},
        )
        self.assertEqual(empty_status, 201)
        self.assertEqual((delete_status, repeat_delete_status), (200, 200))
        self.assertEqual(repeat_deleted["deck"]["deck_id"], deleted["deck"]["deck_id"])
        self.assertEqual(self.count("decks"), 1)

        # Concept creation and edit retries should each apply once.
        first = self.create_concept(deck["deck"]["deck_id"], "First", "first", "http-concept-1")
        repeat_first = self.create_concept(deck["deck"]["deck_id"], "First", "first", "http-concept-1")
        self.assertEqual(repeat_first["concept"]["concept_id"], first["concept"]["concept_id"])
        self.create_concept(deck["deck"]["deck_id"], "Second", "second", "http-concept-2")
        updated_status, updated = self.request_json(
            "PUT",
            f"/api/concepts/{first['concept']['concept_id']}",
            {"title": "First edited", "markdown": "edited", "idempotency_key": "http-update-1"},
        )
        repeat_updated_status, repeat_updated = self.request_json(
            "PUT",
            f"/api/concepts/{first['concept']['concept_id']}",
            {"title": "First edited", "markdown": "edited", "idempotency_key": "http-update-1"},
        )
        self.assertEqual((updated_status, repeat_updated_status), (200, 200))
        self.assertEqual(repeat_updated["concept"]["source_revision"], updated["concept"]["source_revision"])
        self.assertEqual(self.count("concepts"), 2)
        self.create_concept(deck["deck"]["deck_id"], "Third", "third", "http-concept-3")

        # Session start and explicit advance retries should not skip queued work.
        session_status, session_payload = self.post_json(
            f"/api/decks/{deck['deck']['deck_id']}/sessions",
            {"idempotency_key": "http-session"},
        )
        repeat_session_status, repeat_session_payload = self.post_json(
            f"/api/decks/{deck['deck']['deck_id']}/sessions",
            {"idempotency_key": "http-session"},
        )
        session = session_payload["session"]
        active = session["active_item"]
        self.assertEqual((session_status, repeat_session_status), (201, 201))
        self.assertEqual(repeat_session_payload["session"]["session_id"], session["session_id"])
        self.assertEqual(self.count("review_sessions"), 1)
        get_next_status, _ = self.request_json("GET", f"/api/sessions/{session['session_id']}/next")
        self.assertEqual(get_next_status, 405)

        self.post_json(
            f"/api/sessions/{session['session_id']}/attempts",
            {
                "concept_id": active["concept_id"],
                "question_id": active["question_id"],
                "answer_markdown": "good",
                "idempotency_key": "http-attempt-1",
            },
        )
        next_status, next_payload = self.post_json(
            f"/api/sessions/{session['session_id']}/next",
            {"idempotency_key": "http-next-1"},
        )
        repeat_next_status, repeat_next_payload = self.post_json(
            f"/api/sessions/{session['session_id']}/next",
            {"idempotency_key": "http-next-1"},
        )
        self.assertEqual((next_status, repeat_next_status), (200, 200))
        self.assertEqual(
            repeat_next_payload["session"]["active_item"]["question_id"],
            next_payload["session"]["active_item"]["question_id"],
        )

        # Completing an already-drained session should create only one generation batch.
        active = next_payload["session"]["active_item"]
        self.post_json(
            f"/api/sessions/{session['session_id']}/attempts",
            {
                "concept_id": active["concept_id"],
                "question_id": active["question_id"],
                "answer_markdown": "good",
                "idempotency_key": "http-attempt-2",
            },
        )
        next2_status, next2_payload = self.post_json(
            f"/api/sessions/{session['session_id']}/next", {"idempotency_key": "http-next-2"}
        )
        self.assertEqual(next2_status, 200)
        # Three concepts have active questions by session start, not two: editing "First" above
        # (via a direct PUT, not the create_concept() helper) stales its question, and "Third"'s own
        # creation call processes the generation batch that re-queued it -- so the edited concept's
        # replacement question lands before the session is started, alongside "Second" and "Third".
        active = next2_payload["session"]["active_item"]
        self.post_json(
            f"/api/sessions/{session['session_id']}/attempts",
            {
                "concept_id": active["concept_id"],
                "question_id": active["question_id"],
                "answer_markdown": "good",
                "idempotency_key": "http-attempt-3",
            },
        )
        self.post_json(f"/api/sessions/{session['session_id']}/next", {"idempotency_key": "http-next-3"})
        finish_status, finish = self.post_json(
            f"/api/sessions/{session['session_id']}/finish",
            {"idempotency_key": "http-finish"},
        )
        repeat_finish_status, repeat_finish = self.post_json(
            f"/api/sessions/{session['session_id']}/finish",
            {"idempotency_key": "http-finish"},
        )
        self.assertEqual((finish_status, repeat_finish_status), (200, 200))
        self.assertEqual(repeat_finish["session"]["session_id"], finish["session"]["session_id"])
        # Regeneration is queued immediately per answer now (not batched at session close), into the
        # one singleton "replacement" batch every immediate-regeneration call site shares.
        self.assertEqual(self.count_where("generation_batches", "purpose = 'replacement'"), 1)

    # Confirms the HTTP route is wired to TrainerApp.sync_roam_nodes correctly (the underlying logic
    # itself is covered by tests/test_roam_sync.py).
    def test_roam_nodes_sync_route_indexes_a_node(self):
        content = ":PROPERTIES:\n:ID:       http-node-a\n:END:\n#+title: HTTP Node A\n\nBody text.\n"
        status, payload = self.post_json(
            "/api/roam-nodes/sync",
            {"nodes": [{"path": "roam/a.org", "content": content}], "idempotency_key": "roam-sync-1"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["indexed_node_ids"], ["http-node-a"])
        self.assertEqual(self.count("roam_nodes"), 1)

    # Ensures repeated stop requests do not duplicate durable retry state.
    def test_replayed_stop_keeps_one_retry_marker(self):
        deck = self.post_json("/api/decks", {"title": "Stop Deck", "idempotency_key": "stop-deck"})[1]["deck"]
        self.create_concept(deck["deck_id"], "Stop Concept", "body", "stop-concept")
        session = self.post_json(f"/api/decks/{deck['deck_id']}/sessions", {"idempotency_key": "stop-session"})[1][
            "session"
        ]
        active = session["active_item"]
        self.post_json(
            f"/api/sessions/{session['session_id']}/attempts",
            {
                "concept_id": active["concept_id"],
                "question_id": active["question_id"],
                "answer_markdown": "again",
                "idempotency_key": "stop-attempt",
            },
        )

        first_status, first = self.post_json(
            f"/api/sessions/{session['session_id']}/finish",
            {"idempotency_key": "stop-key"},
        )
        repeat_status, repeat = self.post_json(
            f"/api/sessions/{session['session_id']}/finish",
            {"idempotency_key": "stop-key"},
        )

        self.assertEqual((first_status, repeat_status), (200, 200))
        self.assertEqual(repeat["session"]["session_id"], first["session"]["session_id"])
        self.assertEqual(
            self.app.store.one("SELECT COUNT(*) AS count FROM prepared_questions WHERE retry_enqueued_at IS NOT NULL")[
                "count"
            ],
            1,
        )

    # Ensures tutor-stream retry replay does not duplicate transcript rows.
    def test_replayed_tutor_stream_keeps_single_transcript_pair(self):
        deck = self.post_json("/api/decks", {"title": "Tutor Deck", "idempotency_key": "tutor-deck"})[1]["deck"]
        self.create_concept(deck["deck_id"], "Tutor Concept", "body", "tutor-concept")
        session = self.post_json(f"/api/decks/{deck['deck_id']}/sessions", {"idempotency_key": "tutor-session"})[1][
            "session"
        ]

        first_status, first_events = self.post_sse(
            f"/api/sessions/{session['session_id']}/tutor-stream",
            {"message": "help me", "idempotency_key": "tutor-message"},
        )
        repeat_status, repeat_events = self.post_sse(
            f"/api/sessions/{session['session_id']}/tutor-stream",
            {"message": "help me", "idempotency_key": "tutor-message"},
        )

        self.assertEqual((first_status, repeat_status), (200, 200))
        self.assertEqual(self.completed_text(repeat_events), self.completed_text(first_events))
        self.assertEqual(self.count("tutor_messages"), 2)
        self.assertEqual(self.count("tutor_jobs"), 1)

    # Ensures the Anki-style review controls are exposed as idempotent HTTP mutations.
    def test_replayed_reveal_rating_next_and_focus_mutations(self):
        deck = self.post_json("/api/decks", {"title": "Review Deck", "idempotency_key": "review-deck"})[1]["deck"]
        self.create_concept(deck["deck_id"], "Review Concept 1", "body 1", "review-concept-1")
        self.create_concept(deck["deck_id"], "Review Concept 2", "body 2", "review-concept-2")
        session = self.post_json(f"/api/decks/{deck['deck_id']}/sessions", {"idempotency_key": "review-session"})[1][
            "session"
        ]
        first_presentation_id = session["active_item"]["presentation_id"]

        reveal_status, revealed = self.post_json(
            f"/api/sessions/{session['session_id']}/show-answer",
            {"idempotency_key": "review-reveal"},
        )
        repeat_reveal_status, repeat_revealed = self.post_json(
            f"/api/sessions/{session['session_id']}/show-answer",
            {"idempotency_key": "review-reveal"},
        )
        self.assertEqual((reveal_status, repeat_reveal_status), (200, 200))
        self.assertEqual(
            repeat_revealed["session"]["active_item"]["presentation_id"],
            revealed["session"]["active_item"]["presentation_id"],
        )
        self.assertTrue(revealed["session"]["active_item"]["answer_revealed"])

        rating_status, rated = self.post_json(
            f"/api/sessions/{session['session_id']}/ratings",
            {"label": "Good", "idempotency_key": "review-rating"},
        )
        repeat_rating_status, repeat_rated = self.post_json(
            f"/api/sessions/{session['session_id']}/ratings",
            {"label": "Good", "idempotency_key": "review-rating"},
        )
        self.assertEqual((rating_status, repeat_rating_status), (201, 201))
        self.assertEqual(repeat_rated["attempt"]["attempt_id"], rated["attempt"]["attempt_id"])
        self.assertEqual(self.count("review_attempts"), 1)
        self.assertEqual(self.count("schedule_decisions"), 1)

        second_presentation_id = rated["session"]["active_item"]["presentation_id"]
        focus_status, focused = self.post_json(
            f"/api/sessions/{session['session_id']}/focus",
            {"presentation_id": first_presentation_id, "idempotency_key": "review-focus"},
        )
        repeat_focus_status, repeat_focused = self.post_json(
            f"/api/sessions/{session['session_id']}/focus",
            {"presentation_id": first_presentation_id, "idempotency_key": "review-focus"},
        )
        self.assertEqual((focus_status, repeat_focus_status), (200, 200))
        self.assertEqual(focused["session"]["active_item"]["presentation_id"], first_presentation_id)
        self.assertEqual(repeat_focused["session"]["active_item"]["presentation_id"], first_presentation_id)
        self.assertNotEqual(second_presentation_id, first_presentation_id)

    # Ensures concurrent double-click attempts with one key cannot double-apply.
    def test_concurrent_duplicate_attempt_posts_record_one_answer(self):
        deck = self.post_json("/api/decks", {"title": "Click Deck", "idempotency_key": "click-deck"})[1]["deck"]
        self.create_concept(deck["deck_id"], "Click Concept", "body", "click-concept")
        session = self.post_json(f"/api/decks/{deck['deck_id']}/sessions", {"idempotency_key": "click-session"})[1][
            "session"
        ]
        active = session["active_item"]
        body = {
            "concept_id": active["concept_id"],
            "question_id": active["question_id"],
            "answer_markdown": "good",
            "idempotency_key": "click-attempt",
        }

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    lambda _: self.post_json(f"/api/sessions/{session['session_id']}/attempts", body),
                    range(2),
                )
            )

        statuses = sorted(status for status, _ in results)
        self.assertEqual(statuses, [201, 400])
        success_payloads = [payload for status, payload in results if status == 201]
        error_payloads = [payload for status, payload in results if status == 400]
        self.assertEqual(error_payloads[0]["error"], "Mutation is already in progress")
        self.assertEqual(self.count("review_attempts"), 1)

        replay_status, replay_payload = self.post_json(f"/api/sessions/{session['session_id']}/attempts", body)
        self.assertEqual(replay_status, 201)
        self.assertEqual(replay_payload["attempt"]["attempt_id"], success_payloads[0]["attempt"]["attempt_id"])

        stale_status, _ = self.post_json(
            f"/api/sessions/{session['session_id']}/attempts",
            {**body, "idempotency_key": "click-attempt-new-key"},
        )
        self.assertEqual(stale_status, 400)
        self.assertEqual(self.count("review_attempts"), 1)

    def test_static_katex_assets_and_csp(self):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            conn.request("GET", "/")
            res = conn.getresponse()
            self.assertEqual(res.status, 200)
            csp = res.getheader("Content-Security-Policy")
            self.assertIn("style-src 'self' 'unsafe-inline'", csp)
            self.assertIn("font-src 'self'", csp)
            html = res.read().decode("utf-8")
            # The React app renders its DOM at runtime, so specific element IDs no longer appear
            # in the raw HTML source; check for the SPA shell (root mount point + module entry)
            # and the self-hosted KaTeX stylesheet link instead.
            self.assertIn('<div id="root">', html)
            self.assertIn('<script type="module"', html)
            self.assertIn("/vendor/katex/katex.min.css", html)

            conn.request("GET", "/vendor/katex/katex.min.css")
            res_css = conn.getresponse()
            self.assertEqual(res_css.status, 200)
            self.assertEqual(res_css.getheader("Content-Type"), "text/css")
            css_data = res_css.read()
            self.assertTrue(len(css_data) > 0)

            conn.request("GET", "/vendor/katex/katex.mjs")
            res_js = conn.getresponse()
            self.assertEqual(res_js.status, 200)
            self.assertEqual(res_js.getheader("Content-Type"), "text/javascript")
            js_data = res_js.read()
            self.assertTrue(len(js_data) > 0)
        finally:
            conn.close()

    def create_concept(self, deck_id: str, title: str, markdown: str, key: str):
        status, payload = self.post_json(
            "/api/concepts",
            {
                "deck_id": deck_id,
                "title": title,
                "markdown": markdown,
                "idempotency_key": key,
            },
        )
        self.assertEqual(status, 201)
        self.app.process_generation_batches()
        return payload

    def post_json(self, path: str, body: dict):
        return self.request_json("POST", path, body)

    def request_json(self, method: str, path: str, body: dict = None):
        raw = json.dumps(body).encode("utf-8") if body is not None else None
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            conn.request(method, path, body=raw, headers={"Content-Type": "application/json"})
            response = conn.getresponse()
            payload = json.loads(response.read().decode("utf-8"))
            return response.status, payload
        finally:
            conn.close()

    def post_sse(self, path: str, body: dict):
        raw = json.dumps(body).encode("utf-8")
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            conn.request("POST", path, body=raw, headers={"Content-Type": "application/json"})
            response = conn.getresponse()
            text = response.read().decode("utf-8")
            return response.status, self.parse_sse(text)
        finally:
            conn.close()

    def parse_sse(self, text: str):
        events = []
        for block in text.strip().split("\n\n"):
            data = [line[len("data: "):] for line in block.splitlines() if line.startswith("data: ")]
            if data:
                events.append(json.loads("".join(data)))
        return events

    def completed_text(self, events) -> str:
        completed = [event for event in events if event["type"] == "message_completed"]
        self.assertEqual(len(completed), 1)
        return completed[0]["text"]

    def count(self, table: str) -> int:
        return self.app.store.one(f"SELECT COUNT(*) AS count FROM {table}")["count"]

    def count_where(self, table: str, where: str) -> int:
        return self.app.store.one(f"SELECT COUNT(*) AS count FROM {table} WHERE {where}")["count"]


if __name__ == "__main__":
    unittest.main()
