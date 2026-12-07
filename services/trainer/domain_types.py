from typing import List, Optional, TypedDict


class Deck(TypedDict):
    deck_id: str
    title: str
    created_at: str
    updated_at: str
    source_revision: Optional[str]


class Concept(TypedDict):
    concept_id: str
    deck_id: str
    title: str
    markdown: str
    created_at: str
    updated_at: str
    source_revision: Optional[str]
    archived: int


class QueueItem(TypedDict):
    concept_id: str
    question_id: str


class RetryQueueItem(QueueItem, total=False):
    enqueued_at: str
    presented_count_at_enqueue: int
    eligible_immediately: bool


class PresentedQueueItem(QueueItem):
    source: str


class QueueState(TypedDict):
    ordinary: List[QueueItem]
    retries: List[RetryQueueItem]
    current: Optional[PresentedQueueItem]
    presented_count: int
    reviewed_concept_ids: List[str]
    resolved_question_ids: List[str]


class ReviewSession(TypedDict):
    session_id: str
    deck_id: str
    status: str
    created_at: str
    updated_at: str
    focused_presentation_id: Optional[str]
    queue_state: QueueState


class ReviewSessionRow(TypedDict):
    session_id: str
    deck_id: str
    status: str
    created_at: str
    updated_at: str
    focused_presentation_id: Optional[str]
    queue_state_json: str
