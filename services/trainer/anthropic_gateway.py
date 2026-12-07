import base64
import hashlib
import io
import json
import math
from typing import Dict, Iterable, List, Optional

from .contracts import RATING_LABELS, SCHEDULING_CONTRACT
from .model_gateway import ModelGateway
from .tutor import GRADE_INSTRUCTION


DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-5"
MAX_STRUCTURED_ATTEMPTS = 3
# max_tokens is required by the API, and only tokens actually generated are billed, so set it high
# enough never to cut a real reply short. Thinking counts against it too.
TUTOR_MAX_TOKENS = 128000  # Sonnet 5's output maximum; fine because the tutor reply is streamed.
STRUCTURED_MAX_TOKENS = 16000  # these calls aren't streamed, and the SDK refuses much higher caps then.


class AnthropicModelGateway(ModelGateway):
    provider = "anthropic"

    def __init__(self, model: str = None, api_key: str = None):
        """Create a cloud-backed gateway using the Anthropic Messages API."""
        if not api_key:
            raise ValueError(
                "ANTHROPIC_API_KEY is not set. Add it to .env to use Claude, or set "
                "TRAINER_MODEL_GATEWAY=stub to run with canned offline answers (for tests and trying the app out)."
            )
        self.model = model or DEFAULT_ANTHROPIC_MODEL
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
        """Ask Claude to return the role-specific structured gateway payload."""
        tool_schema = _tool_schema_for_role(role)
        client = self._client_for_calls()
        system_prompt = _system_prompt(role, output_schema, policy, messages)
        instruction = "Call submit_result with the requested JSON payload."
        user_content: object = instruction
        attachment_blocks = _attachment_blocks(attachments)
        if attachment_blocks:
            user_content = [*attachment_blocks, {"type": "text", "text": instruction}]
        # The model occasionally omits a required field or returns the wrong type despite the
        # declared tool schema (observed for the evaluator role on longer, substantive answers).
        # Retry a bounded number of times rather than surfacing a malformed payload to the caller.
        missing = None
        for _ in range(MAX_STRUCTURED_ATTEMPTS):
            response = client.messages.create(
                model=self.model,
                max_tokens=STRUCTURED_MAX_TOKENS,
                system=system_prompt,
                messages=[
                    {
                        "role": "user",
                        "content": user_content,
                    }
                ],
                tools=[
                    {
                        "name": "submit_result",
                        "description": f"Return the structured {role} result for the trainer backend.",
                        "input_schema": tool_schema,
                        # Makes the API guarantee the input matches the schema -- without it the
                        # model could, and did, leave out a required field (user_feedback_markdown).
                        "strict": True,
                    }
                ],
                tool_choice={"type": "tool", "name": "submit_result"},
            )
            result = _extract_tool_input(response)
            missing = [key for key in tool_schema["required"] if key not in result]
            if not missing:
                result["provenance"] = self._provenance(idempotency_key, result)
                return result
        raise RuntimeError(
            f"Anthropic {role} response omitted required field(s) after {MAX_STRUCTURED_ATTEMPTS} attempts: "
            f"{', '.join(missing)}"
        )

    def stream_text(
        self,
        *,
        role: str,
        messages: List[Dict[str, str]],
        policy: Dict[str, str],
        idempotency_key: str,
        attachments: Optional[List[Dict[str, str]]] = None,
    ) -> Iterable[Dict[str, str]]:
        """Stream tutor text deltas from Claude and finish with a completion event."""
        if role not in ("tutor", "tutor_chat"):
            raise ValueError(f"Unsupported streaming role: {role}")
        collected = []
        client = self._client_for_calls()
        instruction = (
            "Reply as the tutor for the focused review question."
            if role == "tutor"
            else "Reply as the tutor continuing this concept-capture conversation."
        )
        user_content: object = instruction
        # Real attachment bytes are only ever carried here, for messages within the caller's
        # resend window (TUTOR_HISTORY_WINDOW in tutor.py, CONCEPT_CHAT_HISTORY_WINDOW in concept_capture.py);
        # everything else (concept/question context, older messages' text) stays flattened into
        # the system prompt as plain text below.
        attachment_blocks = _attachment_blocks(attachments)
        if attachment_blocks:
            user_content = [*attachment_blocks, {"type": "text", "text": instruction}]
        # A 2048 cap here once ran out mid-thinking on a photo of handwritten working, leaving no text.
        with client.messages.stream(
            model=self.model,
            max_tokens=TUTOR_MAX_TOKENS,
            system=_system_prompt(role, "text", policy, messages),
            messages=[{"role": "user", "content": user_content}],
        ) as stream:
            for text in stream.text_stream:
                collected.append(text)
                yield {"type": "text_delta", "text": text}
            final_text = "".join(collected)
            if not final_text.strip():
                # Never save an empty reply as if it were a real one -- fail so the user sees it.
                stop_reason = stream.get_final_message().stop_reason
                raise RuntimeError(
                    f"The tutor returned an empty reply (stop reason: {stop_reason}). Try sending again."
                )
        yield {
            "type": "message_completed",
            "text": final_text,
            "provenance": self._provenance(idempotency_key, final_text),
        }

    def probe(self) -> None:
        """The smallest real Messages call: run only while the service has an open problem.
        A real message rather than e.g. a models lookup, so a key that's valid but
        can't actually send messages (no credit left) still counts as broken."""
        self._client_for_calls().messages.create(
            model=self.model, max_tokens=1, messages=[{"role": "user", "content": "ping"}]
        )

    def _client_for_calls(self):
        if self._client is None:
            try:
                from anthropic import Anthropic
            except ImportError as exc:
                raise RuntimeError("Anthropic cloud mode requires `pip install -r requirements.txt`") from exc
            self._client = Anthropic(api_key=self._api_key)
        return self._client

    def _provenance(self, idempotency_key: str, response_payload) -> Dict[str, str]:
        response_body = json.dumps(response_payload, sort_keys=True) if not isinstance(response_payload, str) else response_payload
        return {
            "provider": self.provider,
            "model": self.model,
            "prompt_revision": "anthropic-messages/v1",
            "request_hash": f"sha256:{hashlib.sha256(idempotency_key.encode('utf-8')).hexdigest()}",
            "response_hash": f"sha256:{hashlib.sha256(response_body.encode('utf-8')).hexdigest()}",
        }


def _attachment_blocks(attachments: Optional[List[Dict[str, str]]]) -> List[Dict]:
    """Builds one content block per attachment (image or PDF), each preceded by a short text
    label when it's not from the current turn -- so the model knows it may be discussing
    something raised a few messages back, not necessarily the literal latest message."""
    blocks: List[Dict] = []
    for attachment in attachments or []:
        if attachment.get("historical"):
            filename = attachment.get("filename")
            label = "[Attachment from earlier in this conversation" + (f": {filename}]" if filename else "]")
            blocks.append({"type": "text", "text": label})
        media_type = attachment["media_type"]
        block_type = "document" if media_type == "application/pdf" else "image"
        data = attachment["data_base64"]
        if block_type == "image":
            data = _fit_image_for_model(data)
        blocks.append({"type": block_type, "source": {"type": "base64", "media_type": media_type, "data": data}})
    return blocks


# The largest image the model takes without scaling it down itself (Sonnet 5 and the Opus 4.7+
# tier): 2576 px on the long edge and about 3.75 megapixels. Anything bigger gains nothing, and
# past 8000 px on a side the API rejects the request outright -- so shrink to this, once, here.
MAX_IMAGE_LONG_EDGE = 2576
MAX_IMAGE_PIXELS = 3_750_000


def _fit_image_for_model(data_base64: str) -> str:
    """Returns the image scaled down (aspect ratio kept, same format) to fit the model's native
    resolution, or unchanged if it already fits. The stored original is never touched."""
    from PIL import Image

    raw = base64.b64decode(data_base64)
    with Image.open(io.BytesIO(raw)) as image:
        width, height = image.size
        scale = min(1.0, MAX_IMAGE_LONG_EDGE / max(width, height), math.sqrt(MAX_IMAGE_PIXELS / (width * height)))
        if scale >= 1.0:
            return data_base64
        image_format = image.format
        resized = image.resize((max(1, int(width * scale)), max(1, int(height * scale))), Image.LANCZOS)
    out = io.BytesIO()
    resized.save(out, format=image_format, **({"quality": 90} if image_format == "JPEG" else {}))
    return base64.b64encode(out.getvalue()).decode("ascii")


def _tool_schema_for_role(role: str) -> Dict:
    if role == "concept_drafter":
        return {
            "type": "object",
            "additionalProperties": False,
            "required": ["title", "markdown"],
            "properties": {
                "title": {"type": "string"},
                "markdown": {"type": "string"},
            },
        }
    if role == "question_generator":
        return {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "user_question_markdown",
                "hidden_reference_answer",
                "hidden_rubric",
                "tested_aspect",
                "variation_type",
            ],
            "properties": {
                "user_question_markdown": {"type": "string"},
                "hidden_reference_answer": {"type": "string"},
                "hidden_rubric": {"type": "string"},
                "tested_aspect": {"type": "string"},
                "variation_type": {"type": "string"},
            },
        }
    if role == "roam_impact_check":
        return {
            "type": "object",
            "additionalProperties": False,
            "required": ["affected", "reason"],
            "properties": {
                "affected": {"type": "boolean"},
                "reason": {"type": "string"},
            },
        }
    if role == "evaluator":
        # Structured fields are declared before the free-form feedback text. When the long-form
        # `user_feedback_markdown` prose came first, Claude would sometimes drift out of strict
        # tool-call mode partway through and free-text the remaining fields (e.g. emit `diagnosis`
        # as a string containing leaked `<parameter>`-style text, dropping `confidence` entirely)
        # for substantive answers that warrant a detailed critique. Ordering constrained fields
        # first reliably avoided this in testing.
        return {
            "type": "object",
            "additionalProperties": False,
            # scheduling_signal is required even though an "ungraded" verdict mustn't have one:
            # optional, the model sometimes left it out of a "graded" verdict (2026-11-23), and
            # strict tool use only enforces required fields. Evaluator.assess drops it when ungraded.
            "required": ["verdict", "diagnosis", "confidence", "scheduling_signal", "user_feedback_markdown"],
            "properties": {
                # "ungraded" means the learner's reply to the *last* time this question was shown is
                # too sparse/interrupted/incomplete to judge recall from -- e.g. a half-finished
                # sentence, or clearly cut off. Its scheduling_signal is then ignored.
                "verdict": {"enum": ["graded", "ungraded"]},
                "diagnosis": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["demonstrated", "gaps", "next_focus"],
                    "properties": {
                        "demonstrated": {"type": "array", "items": {"type": "string"}},
                        "gaps": {"type": "array", "items": {"type": "string"}},
                        "next_focus": {"type": "string"},
                    },
                },
                # Strict tool use doesn't support minimum/maximum; contracts.py checks the range.
                "confidence": {"type": "number", "description": "Between 0 and 1."},
                "scheduling_signal": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["contract", "rating", "label"],
                    "properties": {
                        "contract": {"const": SCHEDULING_CONTRACT},
                        "rating": {"enum": sorted(RATING_LABELS.keys())},
                        "label": {"enum": list(RATING_LABELS.values())},
                    },
                },
                "ungraded_reason": {"type": "string"},
                "user_feedback_markdown": {"type": "string"},
            },
        }
    raise ValueError(f"Unsupported structured role: {role}")


def _system_prompt(role: str, output_schema: str, policy: Dict[str, str], messages: List[Dict[str, str]]) -> str:
    context = "\n\n".join(
        f"{item.get('role', 'message')}:{item.get('name', 'message')}\n{item.get('content', '')}"
        for item in messages
    )
    if role == "question_generator":
        task = (
            "Generate one concise active-recall question for the concept. "
            "Ask exactly one thing: no numbered or lettered parts, no 'bonus', and no prose that chains "
            "several asks either ('show X, then explain Y', 'explain why A and why B; what goes wrong "
            "if C?', 'contrast this with D') -- pick the single most important of them and ask only "
            "that, as one question. Don't try to cover the whole concept -- the learner answers in "
            "writing, for every concept in a review, so each review asks a single question. Choose the "
            "one question with the highest impact right now: the most central idea, or the gap or next "
            "focus the evaluator notes point to. It should be answerable in a short paragraph, or as a "
            "short exercise with a single result. "
            "The hidden reference answer must be enough for a learner to self-grade after revealing it. "
            "When it suits the concept, frame the question as a practical exercise to work through -- e.g. "
            "solving an equation, applying a formula, working through a short example -- rather than only "
            "asking the learner to explain or recall a fact; it is still just a question with the same "
            "hidden reference answer and rubric, simply posed as something to do instead of something to "
            "state. Use your own judgment on when an exercise fits the concept and when a direct question "
            "is more natural; don't force one where it would be awkward, and don't let exercises crowd out "
            "comprehension questions either -- balance both based on what actually suits this concept. "
            "If the concept is a scientific paper, provide some context to the question you ask - don't turn "
            "the question into a test of whether the user remembers the mapping from paper name to concepts "
            "discussed in that paper. Instead, test understanding of those concepts."
        )
    elif role == "evaluator":
        task = (
            "Evaluate the learner's performance on this concept using the whole conversation for "
            "context (prior presentations, discussion, hints given). Any attached images/PDFs are "
            "reference material the learner discussed with the tutor -- use them to judge whether "
            "an answer that leaned on one was actually correct, not as something to grade in "
            "itself. However, judge whether the "
            "*last presentation's reply* (provided separately as 'last_presentation_answer') is "
            "actually complete enough to grade at all -- look only at that last reply for this "
            "judgment, not the earlier history. If it is clearly incomplete, interrupted, or too "
            "sparse to tell whether the learner recalled the answer (e.g. a half-finished sentence, "
            "a stray word, an empty or near-empty reply), set verdict to 'ungraded', explain why in "
            "ungraded_reason (scheduling_signal is then ignored) -- do not penalize the learner for "
            "being interrupted, and do not let an incomplete last reply drag down an otherwise solid "
            "discussion. Otherwise set verdict to 'graded' and return exactly one FSRS-style "
            "scheduling signal: Again, Hard, Good, or Easy."
        )
    elif role == "tutor":
        task = (
            "Act as a tutor for the focused review question. Be helpful, concise, and ask follow-up questions only when useful. "
            "The learner may attach images and/or PDFs (e.g. a paper, a screenshot, hand-written notes) -- read and discuss "
            "them directly; an attachment labeled as being from earlier in the conversation is still fair game for a "
            "follow-up question even if it wasn't just sent. "
            + GRADE_INSTRUCTION
        )
    elif role == "tutor_chat":
        task = (
            "Act as the same tutor, but for an open-ended conversation whose goal is to help the learner capture a new "
            "concept they want to remember -- not to grade an answer. Be helpful and concise. The learner may share images "
            "and/or PDFs (e.g. a paper, a screenshot of a diagram, hand-written notes) -- read and discuss them directly; "
            "an attachment labeled as being from earlier in the conversation is still fair game for a follow-up question "
            "even if it wasn't just sent. Do not output a GRADE "
            "line; there is nothing being graded here. You have no tool to save or persist anything yourself. When the "
            "learner asks you to save, capture, or record what you've discussed (e.g. \"can you save it?\", \"make this "
            "a concept\"), tell them -- briefly, don't belabor it -- to click the 'Draft Concept' button above the chat: "
            "it turns this conversation into an editable concept they can review and save themselves. Never claim you "
            "cannot help them save it at all; that button is exactly how they do it. The learner may already have a "
            "draft open (see current_draft_summary below) that they've hand-edited beyond what this chat says -- if so, "
            "treat it as the current source of truth and interpret their messages (e.g. \"make it shorter\", \"add an "
            "example\") as refinements to that draft, not to the original chat transcript."
        )
    elif role == "roam_impact_check":
        task = (
            "A linked org-roam note this concept (or one of its questions) depends on has changed. Given the concept's "
            "own text, its current question's hidden reference answer, and a summary of what changed in the linked "
            "note, judge whether the concept or question is now inaccurate, incomplete, or outdated because of that "
            "change. Answer false for cosmetic edits (typos, formatting, unrelated additions) that don't affect what's "
            "being tested here."
        )
    elif role == "concept_drafter":
        task = (
            "Given the conversation so far (and any discussed images/PDFs), draft one concept: a stable Markdown note the "
            "learner wants to retain, synthesizing the discussion into a clear, self-contained explanation -- not a "
            "transcript of the chat. Give it a short, descriptive title. If current_draft_summary below shows a draft "
            "already exists, revise that draft in light of the conversation since it was made -- preserve what still "
            "holds, change what the learner asked to change -- rather than resynthesizing the whole chat from scratch."
        )
    else:
        task = f"Handle trainer role: {role}."
    return "\n\n".join(
        [
            task,
            f"Output schema marker: {output_schema}",
            f"Policy: {json.dumps(policy, sort_keys=True)}",
            "Trainer context:",
            context,
        ]
    )


def _extract_tool_input(response) -> Dict:
    for block in response.content:
        if getattr(block, "type", None) == "tool_use" and getattr(block, "name", None) == "submit_result":
            payload = getattr(block, "input", None)
            if isinstance(payload, dict):
                return payload
    raise RuntimeError("Anthropic response did not call submit_result")
