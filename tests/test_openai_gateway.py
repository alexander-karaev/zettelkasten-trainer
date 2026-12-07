import json
import os
import unittest

from services.trainer.config import model_gateway_from_env
from services.trainer.openai_gateway import OpenAIModelGateway, _strict_schema
from services.trainer.anthropic_gateway import _tool_schema_for_role

QUESTION = {
    "user_question_markdown": "What is the core idea?",
    "hidden_reference_answer": "The concept explains the core idea.",
    "hidden_rubric": "Again through Easy rubric.",
    "tested_aspect": "core idea",
    "variation_type": "direct",
}


class OpenAIGatewayTests(unittest.TestCase):
    def tearDown(self):
        for key in ["TRAINER_MODEL_GATEWAY", "TRAINER_OPENAI_MODEL", "OPENAI_API_KEY"]:
            os.environ.pop(key, None)

    # Ensures TRAINER_MODEL_GATEWAY=openai picks the OpenAI gateway with the configured model.
    def test_model_gateway_from_env_loads_openai_option(self):
        os.environ.update(TRAINER_MODEL_GATEWAY="openai", TRAINER_OPENAI_MODEL="gpt-test", OPENAI_API_KEY="test-key")

        gateway = model_gateway_from_env()

        self.assertIsInstance(gateway, OpenAIModelGateway)
        self.assertEqual(gateway.model, "gpt-test")

    # Ensures a missing key or model fails at startup and says what to set.
    def test_missing_key_or_model_is_explained(self):
        with self.assertRaisesRegex(ValueError, "OPENAI_API_KEY is not set.*TRAINER_MODEL_GATEWAY=stub"):
            OpenAIModelGateway(model="gpt-test", api_key=None)
        with self.assertRaisesRegex(ValueError, "TRAINER_OPENAI_MODEL is not set"):
            OpenAIModelGateway(model=None, api_key="test-key")

    # Ensures structured calls send the role schema in strict form and read the JSON reply.
    def test_generate_structured_reads_the_json_payload(self):
        gateway = OpenAIModelGateway(model="gpt-test", api_key="test-key")
        gateway._client = FakeClient([FakeResponse(json.dumps(QUESTION))])

        result = gateway.generate_structured(
            role="question_generator",
            messages=[{"role": "system", "name": "concept_title", "content": "Concept"}],
            output_schema="trainer.prepared-question/v1",
            policy={"mode": "cloud"},
            idempotency_key="openai-question",
        )

        self.assertEqual(result["user_question_markdown"], "What is the core idea?")
        self.assertEqual(result["provenance"]["provider"], "openai")
        text_format = gateway._client.responses.requests[0]["text"]["format"]
        self.assertTrue(text_format["strict"])
        self.assertEqual(text_format["schema"], _strict_schema(_tool_schema_for_role("question_generator")))

    # Ensures an optional field the model sends as null (strict mode makes it nullable) is dropped.
    def test_null_optional_fields_are_dropped(self):
        gateway = OpenAIModelGateway(model="gpt-test", api_key="test-key")
        verdict = {
            "verdict": "graded",
            "diagnosis": {"demonstrated": [], "gaps": [], "next_focus": "x"},
            "confidence": 0.8,
            "scheduling_signal": {"contract": "trainer.fsrs-rating/v1", "rating": 3, "label": "Good"},
            "ungraded_reason": None,
            "user_feedback_markdown": "Good.",
        }
        gateway._client = FakeClient([FakeResponse(json.dumps(verdict))])

        result = gateway.generate_structured(
            role="evaluator", messages=[], output_schema="x", policy={}, idempotency_key="k"
        )

        self.assertNotIn("ungraded_reason", result)
        self.assertEqual(result["scheduling_signal"]["rating"], 3)

    # Ensures a reply without the payload (e.g. a refusal) is retried, then raises.
    def test_retries_then_raises_without_a_payload(self):
        gateway = OpenAIModelGateway(model="gpt-test", api_key="test-key")
        gateway._client = FakeClient([FakeResponse(""), FakeResponse(json.dumps(QUESTION))])
        result = gateway.generate_structured(
            role="question_generator", messages=[], output_schema="x", policy={}, idempotency_key="k"
        )
        self.assertEqual(result["tested_aspect"], "core idea")
        self.assertEqual(len(gateway._client.responses.requests), 2)

        gateway._client = FakeClient([FakeResponse("")] * 3)
        with self.assertRaisesRegex(RuntimeError, "OpenAI question_generator response no JSON payload"):
            gateway.generate_structured(
                role="question_generator", messages=[], output_schema="x", policy={}, idempotency_key="k"
            )

    # Ensures images and PDFs go in as data URLs, older ones after a label, before the instruction.
    def test_attachments_are_sent_as_input_parts(self):
        gateway = OpenAIModelGateway(model="gpt-test", api_key="test-key")
        gateway._client = FakeClient([FakeResponse(json.dumps({"title": "T", "markdown": "M"}))])

        gateway.generate_structured(
            role="concept_drafter",
            messages=[],
            output_schema="x",
            policy={},
            idempotency_key="k",
            attachments=[
                {"media_type": "application/pdf", "data_base64": "UERG", "filename": "paper.pdf", "historical": True}
            ],
        )

        [message] = gateway._client.responses.requests[0]["input"]
        types = [part["type"] for part in message["content"]]
        self.assertEqual(types, ["input_text", "input_file", "input_text"])
        self.assertIn("paper.pdf", message["content"][0]["text"])
        self.assertEqual(message["content"][1]["file_data"], "data:application/pdf;base64,UERG")

    # Ensures tutor replies stream deltas and finish with the accumulated message.
    def test_stream_text_emits_deltas_and_completion(self):
        gateway = OpenAIModelGateway(model="gpt-test", api_key="test-key")
        gateway._client = FakeClient(stream=FakeStream(["hello ", "learner"]))

        events = list(
            gateway.stream_text(role="tutor", messages=[], policy={}, idempotency_key="openai-tutor")
        )

        self.assertEqual([event["type"] for event in events], ["text_delta", "text_delta", "message_completed"])
        self.assertEqual(events[-1]["text"], "hello learner")
        self.assertEqual(events[-1]["provenance"]["model"], "gpt-test")

    # Ensures an empty streamed reply fails instead of being saved.
    def test_empty_stream_raises(self):
        gateway = OpenAIModelGateway(model="gpt-test", api_key="test-key")
        gateway._client = FakeClient(stream=FakeStream([]))
        with self.assertRaisesRegex(RuntimeError, "empty reply \\(reason: max_output_tokens\\)"):
            list(gateway.stream_text(role="tutor", messages=[], policy={}, idempotency_key="k"))


class FakeClient:
    def __init__(self, responses=(), stream=None):
        self.responses = FakeResponses(list(responses), stream)


class FakeResponses:
    def __init__(self, queued, stream):
        self.queued = queued
        self.stream_response = stream
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        return self.queued.pop(0)

    def stream(self, **kwargs):
        self.requests.append(kwargs)
        return self.stream_response


class FakeResponse:
    def __init__(self, output_text, status="completed"):
        self.output_text = output_text
        self.status = status


class FakeEvent:
    def __init__(self, delta):
        self.type = "response.output_text.delta"
        self.delta = delta


class FakeStream:
    def __init__(self, chunks):
        self.events = [FakeEvent(chunk) for chunk in chunks]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def __iter__(self):
        return iter(self.events)

    def get_final_response(self):
        response = FakeResponse("", status="incomplete")
        response.incomplete_details = type("Details", (), {"reason": "max_output_tokens"})()
        return response


if __name__ == "__main__":
    unittest.main()
