import sqlite3
import unittest

from services.trainer.application import AppError
from services.trainer.local_gateway import DeterministicModelGateway
from services.trainer.storage import Store
from tests.sandbox import TestSandbox


class ConceptChatSingletonTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()
        self.addCleanup(self.sandbox.cleanup)
        self.app = self.sandbox.app(DeterministicModelGateway())

    def test_starting_a_second_chat_while_one_is_active_is_rejected(self):
        self.app.create_concept_chat(deck_id=None, idempotency_key="chat-1")
        with self.assertRaises(AppError):
            self.app.create_concept_chat(deck_id=None, idempotency_key="chat-2")

    def test_get_current_reflects_none_then_the_active_chat(self):
        self.assertIsNone(self.app.get_current_concept_chat()["chat"])
        chat = self.app.create_concept_chat(deck_id=None, idempotency_key="chat-1")["chat"]
        current = self.app.get_current_concept_chat()
        self.assertEqual(current["chat"]["chat_id"], chat["chat_id"])
        self.assertEqual(current["messages"], [])

    def test_discard_frees_the_slot_for_a_new_chat(self):
        chat = self.app.create_concept_chat(deck_id=None, idempotency_key="chat-1")["chat"]
        self.app.conclude_concept_chat(reason="discarded", concept_id=None, idempotency_key="discard-1")
        self.assertIsNone(self.app.get_current_concept_chat()["chat"])
        new_chat = self.app.create_concept_chat(deck_id=None, idempotency_key="chat-2")["chat"]
        self.assertNotEqual(new_chat["chat_id"], chat["chat_id"])

    def test_discarded_chat_has_no_concept_id(self):
        self.app.create_concept_chat(deck_id=None, idempotency_key="chat-1")
        result = self.app.conclude_concept_chat(reason="discarded", concept_id=None, idempotency_key="discard-1")
        self.assertEqual(result["chat"]["status"], "archived")
        self.assertIsNone(result["chat"]["concept_id"])

    def test_saved_chat_records_the_resulting_concept_id(self):
        self.app.create_concept_chat(deck_id=None, idempotency_key="chat-1")
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = self.app.create_concept(
            deck_id=deck["deck_id"], title="Segue", markdown="A segue connects ideas.", idempotency_key="concept"
        )["concept"]
        result = self.app.conclude_concept_chat(
            reason="saved", concept_id=concept["concept_id"], idempotency_key="save-1"
        )
        self.assertEqual(result["chat"]["concept_id"], concept["concept_id"])
        self.assertIsNone(self.app.get_current_concept_chat()["chat"])

    def test_discard_with_a_stale_expected_chat_id_is_rejected(self):
        self.app.create_concept_chat(deck_id=None, idempotency_key="chat-1")
        self.app.conclude_concept_chat(reason="discarded", concept_id=None, idempotency_key="discard-1")
        new_chat = self.app.create_concept_chat(deck_id=None, idempotency_key="chat-2")["chat"]
        with self.assertRaises(AppError):
            self.app.conclude_concept_chat(
                reason="discarded",
                concept_id=None,
                idempotency_key="discard-stale",
                expected_chat_id="not-" + new_chat["chat_id"],
            )

    def test_sending_a_message_with_no_chat_id_implicitly_creates_one(self):
        self.assertIsNone(self.app.get_current_concept_chat()["chat"])
        list(
            self.app.concept_chat_stream(chat_id=None, message="Let's draft a concept.", idempotency_key="msg-1")
        )
        current = self.app.get_current_concept_chat()
        self.assertIsNotNone(current["chat"])
        self.assertEqual(len(current["messages"]), 2)  # user + assistant

    def test_editing_concept_id_is_set_immediately_and_survives_rebuild(self):
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = self.app.create_concept(
            deck_id=deck["deck_id"], title="Segue", markdown="A segue connects ideas.", idempotency_key="concept"
        )["concept"]
        chat = self.app.start_concept_edit_chat(concept_id=concept["concept_id"], idempotency_key="edit-chat")["chat"]
        self.assertEqual(chat["editing_concept_id"], concept["concept_id"])

        self.app.rebuild_projection()

        current = self.app.get_current_concept_chat()["chat"]
        self.assertEqual(current["chat_id"], chat["chat_id"])
        self.assertEqual(current["editing_concept_id"], concept["concept_id"])

    def test_concluded_chat_status_and_concept_id_survive_rebuild(self):
        self.app.create_concept_chat(deck_id=None, idempotency_key="chat-1")
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        concept = self.app.create_concept(
            deck_id=deck["deck_id"], title="Segue", markdown="A segue connects ideas.", idempotency_key="concept"
        )["concept"]
        self.app.conclude_concept_chat(reason="saved", concept_id=concept["concept_id"], idempotency_key="save-1")

        self.app.rebuild_projection()

        self.assertIsNone(self.app.get_current_concept_chat()["chat"])

    def test_the_database_itself_refuses_a_second_active_row(self):
        self.app.create_concept_chat(deck_id=None, idempotency_key="chat-1")
        with self.assertRaises(Exception):
            with self.app.store.connect() as conn:
                conn.execute(
                    """
                    INSERT INTO concept_chats (chat_id, deck_id, status, created_at, updated_at)
                    VALUES ('bypass-chat', NULL, 'active', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
                    """
                )

    def test_a_preexisting_install_with_many_active_chats_is_migrated_to_exactly_one(self):
        # Build the pre-fix schema directly (no unique index), since once an app has run with the
        # new schema, the index is already there and a second 'active' row can't even be inserted.
        db_path = str(self.sandbox.paths("legacy")["db_path"])
        conn = sqlite3.connect(db_path)
        conn.execute(
            """
            CREATE TABLE concept_chats (
              chat_id TEXT PRIMARY KEY, deck_id TEXT,
              status TEXT NOT NULL CHECK (status IN ('active', 'archived')),
              created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )
            """
        )
        for i in range(3):
            conn.execute(
                "INSERT INTO concept_chats (chat_id, deck_id, status, created_at, updated_at) VALUES (?, NULL, 'active', ?, ?)",
                (f"legacy-chat-{i}", f"2026-01-0{i + 1}T00:00:00Z", f"2026-01-0{i + 1}T00:00:00Z"),
            )
        conn.commit()
        conn.close()

        store = Store(db_path)  # running initialize() against this file is the migration path

        rows = store.all("SELECT chat_id, status FROM concept_chats ORDER BY chat_id")
        active = [r for r in rows if r["status"] == "active"]
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["chat_id"], "legacy-chat-2")  # most recently updated


if __name__ == "__main__":
    unittest.main()
