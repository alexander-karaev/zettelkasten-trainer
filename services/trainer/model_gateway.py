from typing import Dict, Iterable, List, Optional, Protocol, runtime_checkable


@runtime_checkable
class ModelGateway(Protocol):
    model: str

    def generate_structured(
        self,
        *,
        role: str,
        messages: List[Dict[str, str]],
        output_schema: str,
        policy: Dict[str, str],
        idempotency_key: str,
        # Each shaped {"media_type": str, "data_base64": str, "filename": str | None,
        # "historical": bool (optional)}. Used by "concept_drafter" (and "evaluator") so the model
        # can see discussed images/PDFs directly, not just a text mention of them.
        attachments: Optional[List[Dict[str, str]]] = None,
    ) -> Dict:
        ...

    def stream_text(
        self,
        *,
        role: str,
        messages: List[Dict[str, str]],
        policy: Dict[str, str],
        idempotency_key: str,
        # Only attachments within the caller's resend window are ever passed this way -- the rest
        # of the conversation stays plain-text in `messages`. See the same shape note above.
        attachments: Optional[List[Dict[str, str]]] = None,
    ) -> Iterable[Dict[str, str]]:
        ...
