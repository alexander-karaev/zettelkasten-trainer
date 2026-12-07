import copy
import hashlib
import json
from typing import Dict, Iterable, List, Optional

from .anthropic_gateway import MAX_STRUCTURED_ATTEMPTS, _fit_image_for_model, _system_prompt, _tool_schema_for_role
from .model_gateway import ModelGateway


class OpenAIModelGateway(ModelGateway):
    """The same roles, prompts and output schemas as AnthropicModelGateway, sent through OpenAI's
    Responses API instead."""

    provider = "openai"

    def __init__(self, model: str = None, api_key: str = None):
        if not api_key:
            raise ValueError(
                "OPENAI_API_KEY is not set. Add it to .env to use OpenAI, or set "
                "TRAINER_MODEL_GATEWAY=stub to run with canned offline answers (for tests and trying the app out)."
            )
        if not model:
            raise ValueError("TRAINER_OPENAI_MODEL is not set. Add the OpenAI model id to .env, e.g. TRAINER_OPENAI_MODEL=gpt-5.")
        self.model = model
        self._api_key = api_key
        self._client = None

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
        """Ask the model for the role's structured payload, as JSON held to the role's schema."""
        role_schema = _tool_schema_for_role(role)
        client = self._client_for_calls()
        user_input = _user_input("Return the requested JSON payload.", attachments)
        # Strict mode guarantees the schema, but a refusal or a reply cut short still comes back
        # without it -- retry a bounded number of times, as the Anthropic gateway does.
        problem = None
        for _ in range(MAX_STRUCTURED_ATTEMPTS):
            response = client.responses.create(
                model=self.model,
                instructions=_system_prompt(role, output_schema, policy, messages),
                input=user_input,
                text={
                    "format": {
                        "type": "json_schema",
                        "name": "submit_result",
                        "schema": _strict_schema(role_schema),
                        "strict": True,
                    }
                },
            )
            try:
                result = json.loads(response.output_text)
            except json.JSONDecodeError:
                problem = f"no JSON payload (status: {response.status})"
                continue
            # Strict mode makes every field required, so optional ones arrive as null: drop them.
            result = {key: value for key, value in result.items() if value is not None or key in role_schema["required"]}
            missing = [key for key in role_schema["required"] if key not in result]
            if not missing:
                result["provenance"] = self._provenance(idempotency_key, result)
                return result
            problem = f"omitted required field(s): {', '.join(missing)}"
        raise RuntimeError(f"OpenAI {role} response {problem} after {MAX_STRUCTURED_ATTEMPTS} attempts")

    def stream_text(
        self,
        *,
        role: str,
        messages: List[Dict[str, str]],
        policy: Dict[str, str],
        idempotency_key: str,
        attachments: Optional[List[Dict[str, str]]] = None,
    ) -> Iterable[Dict[str, str]]:
        """Stream tutor text deltas and finish with a completion event."""
        if role not in ("tutor", "tutor_chat"):
            raise ValueError(f"Unsupported streaming role: {role}")
        instruction = (
            "Reply as the tutor for the focused review question."
            if role == "tutor"
            else "Reply as the tutor continuing this concept-capture conversation."
        )
        collected = []
        with self._client_for_calls().responses.stream(
            model=self.model,
            instructions=_system_prompt(role, "text", policy, messages),
            input=_user_input(instruction, attachments),
        ) as stream:
            for event in stream:
                if event.type == "response.output_text.delta":
                    collected.append(event.delta)
                    yield {"type": "text_delta", "text": event.delta}
            final_text = "".join(collected)
            if not final_text.strip():
                # Never save an empty reply as if it were a real one -- fail so the user sees it.
                final = stream.get_final_response()
                reason = final.incomplete_details.reason if final.incomplete_details else final.status
                raise RuntimeError(f"The tutor returned an empty reply (reason: {reason}). Try sending again.")
        yield {
            "type": "message_completed",
            "text": final_text,
            "provenance": self._provenance(idempotency_key, final_text),
        }

    def probe(self) -> None:
        """The smallest real call, so a key that's valid but has no credit left
        still counts as broken. 16 is the smallest output cap the API accepts."""
        self._client_for_calls().responses.create(model=self.model, input="ping", max_output_tokens=16)

    def _client_for_calls(self):
        if self._client is None:
            try:
                from openai import OpenAI
            except ImportError as exc:
                raise RuntimeError("OpenAI mode requires `pip install -r requirements.txt`") from exc
            self._client = OpenAI(api_key=self._api_key)
        return self._client

    def _provenance(self, idempotency_key: str, response_payload) -> Dict[str, str]:
        response_body = json.dumps(response_payload, sort_keys=True) if not isinstance(response_payload, str) else response_payload
        return {
            "provider": self.provider,
            "model": self.model,
            "prompt_revision": "openai-responses/v1",
            "request_hash": f"sha256:{hashlib.sha256(idempotency_key.encode('utf-8')).hexdigest()}",
            "response_hash": f"sha256:{hashlib.sha256(response_body.encode('utf-8')).hexdigest()}",
        }


def _user_input(instruction: str, attachments: Optional[List[Dict[str, str]]]) -> List[Dict]:
    """One user message: the attachments (each older one after a short label, as in the Anthropic
    gateway), then the instruction."""
    content: List[Dict] = []
    for attachment in attachments or []:
        filename = attachment.get("filename")
        if attachment.get("historical"):
            label = "[Attachment from earlier in this conversation" + (f": {filename}]" if filename else "]")
            content.append({"type": "input_text", "text": label})
        media_type = attachment["media_type"]
        if media_type == "application/pdf":
            content.append(
                {
                    "type": "input_file",
                    "filename": filename or "attachment.pdf",
                    "file_data": f"data:{media_type};base64,{attachment['data_base64']}",
                }
            )
        else:
            data = _fit_image_for_model(attachment["data_base64"])
            content.append({"type": "input_image", "detail": "auto", "image_url": f"data:{media_type};base64,{data}"})
    content.append({"type": "input_text", "text": instruction})
    return [{"role": "user", "content": content}]


_JSON_TYPES = {str: "string", bool: "boolean", int: "integer", float: "number"}


def _strict_schema(schema: Dict) -> Dict:
    """The role schema in the form OpenAI's strict mode accepts: every property listed as
    required (an optional one becomes nullable instead), and `const`/`enum` given an explicit type."""
    schema = copy.deepcopy(schema)
    _make_strict(schema)
    return schema


def _make_strict(node: Dict) -> None:
    if "const" in node:
        node["enum"] = [node.pop("const")]
    if "enum" in node and "type" not in node:
        node["type"] = _JSON_TYPES[type(node["enum"][0])]
    if node.get("type") == "object":
        properties = node.get("properties", {})
        for name, prop in properties.items():
            _make_strict(prop)
            if name not in node.get("required", []):
                prop["type"] = [prop["type"], "null"]
        node["required"] = list(properties)
    if node.get("type") == "array":
        _make_strict(node["items"])
