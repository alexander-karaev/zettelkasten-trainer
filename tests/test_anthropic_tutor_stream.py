import unittest
from types import SimpleNamespace

from services.trainer.anthropic_gateway import TUTOR_MAX_TOKENS, AnthropicModelGateway


class _FakeStream:
    def __init__(self, chunks, stop_reason):
        self.text_stream = iter(chunks)
        self._stop_reason = stop_reason

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return SimpleNamespace(stop_reason=self._stop_reason)


class _FakeClient:
    def __init__(self, chunks, stop_reason):
        self.calls = []
        self.messages = SimpleNamespace(stream=self._stream)
        self._chunks, self._stop_reason = chunks, stop_reason

    def _stream(self, **kwargs):
        self.calls.append(kwargs)
        return _FakeStream(self._chunks, self._stop_reason)


def _gateway(chunks, stop_reason):
    gateway = AnthropicModelGateway(api_key="test-key")
    gateway._client = _FakeClient(chunks, stop_reason)
    return gateway


def _run(gateway):
    return list(
        gateway.stream_text(
            role="tutor",
            messages=[{"role": "user", "content": "This one got a bit strange."}],
            policy={},
            idempotency_key="key",
        )
    )


class AnthropicTutorStreamTests(unittest.TestCase):
    def test_reply_that_runs_out_of_tokens_before_any_text_fails_instead_of_saving_empty(self):
        with self.assertRaisesRegex(RuntimeError, "empty reply.*max_tokens"):
            _run(_gateway([], "max_tokens"))

    def test_normal_reply_streams_and_completes(self):
        gateway = _gateway(["GRADE: Good | ok\n\n", "Nice work."], "end_turn")
        events = _run(gateway)
        self.assertEqual([e["type"] for e in events], ["text_delta", "text_delta", "message_completed"])
        self.assertEqual(events[-1]["text"], "GRADE: Good | ok\n\nNice work.")
        self.assertEqual(gateway._client.calls[0]["max_tokens"], TUTOR_MAX_TOKENS)


if __name__ == "__main__":
    unittest.main()
