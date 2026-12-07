import unittest

from services.trainer.local_gateway import DeterministicModelGateway
from tests.sandbox import TestSandbox


class ConceptChatRebuildTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()
        self.addCleanup(self.sandbox.cleanup)
        self.app = self.sandbox.app(DeterministicModelGateway())

    def test_concept_chat_and_its_messages_survive_rebuild(self):
        deck = self.app.create_deck(title="Notes", idempotency_key="deck")["deck"]
        chat = self.app.create_concept_chat(deck_id=deck["deck_id"], idempotency_key="chat")["chat"]
        list(
            self.app.concept_chat_stream(
                chat_id=chat["chat_id"],
                message="Let's draft a concept about segues.",
                idempotency_key="chat-msg-1",
            )
        )
        before = self.app.get_concept_chat(chat["chat_id"])
        self.assertEqual(before["chat"]["chat_id"], chat["chat_id"])
        self.assertEqual(len(before["messages"]), 2)  # user + assistant

        self.app.rebuild_projection()  # must not raise -- concept chats aren't gated like roam data

        after = self.app.get_concept_chat(chat["chat_id"])
        self.assertEqual(after["chat"]["chat_id"], chat["chat_id"])
        self.assertEqual(after["chat"]["deck_id"], deck["deck_id"])
        self.assertEqual(len(after["messages"]), 2)
        self.assertEqual(after["messages"][0]["content"], before["messages"][0]["content"])
        self.assertEqual(after["messages"][1]["content"], before["messages"][1]["content"])


if __name__ == "__main__":
    unittest.main()
