import os
import unittest

from services.trainer.anthropic_gateway import AnthropicModelGateway
from services.trainer.config import load_local_env, model_gateway_from_env
from services.trainer.local_gateway import DeterministicModelGateway
from tests.sandbox import TestSandbox


class ModelGatewayConfigTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()

    def tearDown(self):
        self.clear_model_env()
        self.sandbox.cleanup()

    # Ensures cloud mode is opt-in and can be configured from a local .env file.
    def test_model_gateway_from_env_loads_anthropic_option(self):
        self.clear_model_env()
        env_path = self.sandbox.root / ".env"
        env_path.write_text(
            "\n".join(
                [
                    "TRAINER_MODEL_GATEWAY=anthropic",
                    "TRAINER_ANTHROPIC_MODEL=claude-test-model",
                    "ANTHROPIC_API_KEY=test-key",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        load_local_env([env_path])
        gateway = model_gateway_from_env()

        self.assertIsInstance(gateway, AnthropicModelGateway)
        self.assertEqual(gateway.model, "claude-test-model")

    # Ensures new users get real Claude by default, not the test stub.
    def test_model_gateway_from_env_defaults_to_anthropic(self):
        self.clear_model_env()
        os.environ["ANTHROPIC_API_KEY"] = "test-key"

        gateway = model_gateway_from_env()

        self.assertIsInstance(gateway, AnthropicModelGateway)

    # Ensures a missing key fails loudly and points at the stub, instead of silently using it.
    def test_model_gateway_from_env_without_key_explains_the_options(self):
        self.clear_model_env()

        with self.assertRaisesRegex(ValueError, "ANTHROPIC_API_KEY is not set.*TRAINER_MODEL_GATEWAY=stub"):
            model_gateway_from_env()

    # Ensures the stub is still available when asked for by name.
    def test_model_gateway_from_env_uses_stub_when_asked(self):
        self.clear_model_env()
        os.environ["TRAINER_MODEL_GATEWAY"] = "stub"

        gateway = model_gateway_from_env()

        self.assertIsInstance(gateway, DeterministicModelGateway)

    # Ensures structured Claude responses are read from the forced tool call.
    def test_anthropic_gateway_generate_structured_extracts_tool_payload(self):
        gateway = AnthropicModelGateway(model="claude-test-model", api_key="test-key")
        gateway._client = FakeAnthropicClient(
            FakeMessage(
                [
                    FakeBlock(
                        type="tool_use",
                        name="submit_result",
                        input={
                            "user_question_markdown": "What is the core idea?",
                            "hidden_reference_answer": "The concept explains the core idea.",
                            "hidden_rubric": "Again through Easy rubric.",
                            "tested_aspect": "core idea",
                            "variation_type": "direct",
                        },
                    )
                ]
            )
        )

        result = gateway.generate_structured(
            role="question_generator",
            messages=[{"role": "system", "name": "concept_title", "content": "Concept"}],
            output_schema="trainer.prepared-question/v1",
            policy={"mode": "cloud"},
            idempotency_key="cloud-question",
        )

        self.assertEqual(result["user_question_markdown"], "What is the core idea?")
        self.assertEqual(result["provenance"]["provider"], "anthropic")
        self.assertEqual(gateway._client.messages.last_request["tool_choice"]["name"], "submit_result")

    # Ensures a malformed tool call (missing a required field) is retried rather than surfaced raw.
    def test_anthropic_gateway_retries_a_malformed_structured_response(self):
        gateway = AnthropicModelGateway(model="claude-test-model", api_key="test-key")
        malformed = FakeMessage(
            [FakeBlock(type="tool_use", name="submit_result", input={"user_question_markdown": "Q"})]
        )
        well_formed = FakeMessage(
            [
                FakeBlock(
                    type="tool_use",
                    name="submit_result",
                    input={
                        "user_question_markdown": "What is the core idea?",
                        "hidden_reference_answer": "The concept explains the core idea.",
                        "hidden_rubric": "Again through Easy rubric.",
                        "tested_aspect": "core idea",
                        "variation_type": "direct",
                    },
                )
            ]
        )
        gateway._client = FakeClientWithMessages(FakeSequentialMessages([malformed, well_formed]))

        result = gateway.generate_structured(
            role="question_generator",
            messages=[{"role": "system", "name": "concept_title", "content": "Concept"}],
            output_schema="trainer.prepared-question/v1",
            policy={"mode": "cloud"},
            idempotency_key="cloud-question-retry",
        )

        self.assertEqual(result["user_question_markdown"], "What is the core idea?")
        self.assertEqual(gateway._client.messages.call_count, 2)

    # Ensures a persistently malformed tool call raises instead of returning a broken payload.
    def test_anthropic_gateway_raises_after_exhausting_retries(self):
        gateway = AnthropicModelGateway(model="claude-test-model", api_key="test-key")
        malformed = FakeMessage(
            [FakeBlock(type="tool_use", name="submit_result", input={"user_question_markdown": "Q"})]
        )
        gateway._client = FakeClientWithMessages(FakeSequentialMessages([malformed, malformed, malformed]))

        with self.assertRaises(RuntimeError):
            gateway.generate_structured(
                role="question_generator",
                messages=[{"role": "system", "name": "concept_title", "content": "Concept"}],
                output_schema="trainer.prepared-question/v1",
                policy={"mode": "cloud"},
                idempotency_key="cloud-question-fail",
            )
        self.assertEqual(gateway._client.messages.call_count, 3)

    # Ensures tutor replies stream deltas and finish with the accumulated message.
    def test_anthropic_gateway_stream_text_emits_completion_event(self):
        gateway = AnthropicModelGateway(model="claude-test-model", api_key="test-key")
        gateway._client = FakeAnthropicClient(FakeStream(["hello ", "learner"]))

        events = list(
            gateway.stream_text(
                role="tutor",
                messages=[{"role": "user", "name": "message", "content": "help"}],
                policy={"mode": "cloud"},
                idempotency_key="cloud-tutor",
            )
        )

        self.assertEqual([event["type"] for event in events], ["text_delta", "text_delta", "message_completed"])
        self.assertEqual(events[-1]["text"], "hello learner")
        self.assertEqual(events[-1]["provenance"]["model"], "claude-test-model")

    def clear_model_env(self) -> None:
        for key in ["TRAINER_MODEL_GATEWAY", "TRAINER_ANTHROPIC_MODEL", "ANTHROPIC_API_KEY"]:
            os.environ.pop(key, None)


class FakeAnthropicClient:
    def __init__(self, response):
        self.messages = FakeMessages(response)


class FakeMessages:
    def __init__(self, response):
        self.response = response
        self.last_request = None
        self.call_count = 0

    def create(self, **kwargs):
        self.last_request = kwargs
        self.call_count += 1
        return self.response

    def stream(self, **kwargs):
        self.last_request = kwargs
        self.call_count += 1
        return self.response


class FakeClientWithMessages:
    def __init__(self, messages):
        self.messages = messages


class FakeSequentialMessages:
    """Returns one queued response per call, for testing retry behavior."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.last_request = None
        self.call_count = 0

    def create(self, **kwargs):
        self.last_request = kwargs
        self.call_count += 1
        return self.responses.pop(0)


class FakeMessage:
    def __init__(self, content):
        self.content = content


class FakeBlock:
    def __init__(self, **fields):
        self.__dict__.update(fields)


class FakeStream:
    def __init__(self, chunks):
        self.text_stream = chunks

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False


if __name__ == "__main__":
    unittest.main()
