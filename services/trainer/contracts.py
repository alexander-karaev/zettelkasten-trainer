from typing import Any, Dict


ASSESSMENT_SCHEMA = "trainer.assessment/v1"
SCHEDULE_DECISION_SCHEMA = "trainer.schedule-decision/v1"
PREPARED_QUESTION_SCHEMA = "trainer.prepared-question/v1"
EVENT_SCHEMA = "trainer.event/v1"
SCHEDULING_CONTRACT = "trainer.fsrs-rating/v1"
TUTOR_GRADE_SCHEMA = "trainer.tutor-grade/v1"
CONCEPT_DRAFT_SCHEMA = "trainer.concept-draft/v1"

RATING_LABELS = {
    1: "Again",
    2: "Hard",
    3: "Good",
    4: "Easy",
}


class ContractError(ValueError):
    pass


def label_for_rating(rating: int) -> str:
    try:
        return RATING_LABELS[rating]
    except KeyError as exc:
        raise ContractError(f"Unsupported rating: {rating}") from exc


def validate_scheduling_signal(signal: Dict[str, Any]) -> Dict[str, Any]:
    if signal.get("contract") != SCHEDULING_CONTRACT:
        raise ContractError(f"Unsupported scheduling contract: {signal.get('contract')}")
    rating = signal.get("rating")
    if type(rating) is not int or rating not in RATING_LABELS:
        raise ContractError(f"Unsupported rating: {rating}")
    label = signal.get("label")
    expected = RATING_LABELS[rating]
    if label != expected:
        raise ContractError(f"Rating label mismatch: expected {expected}, got {label}")
    return signal


def validate_assessment(payload: Dict[str, Any]) -> Dict[str, Any]:
    required = [
        "schema",
        "assessment_id",
        "attempt_id",
        "concept_id",
        "question_id",
        "assessed_at",
        "user_feedback_markdown",
        "diagnosis",
        "confidence",
        "verdict",
        "provenance",
    ]
    _require(payload, required, "assessment")
    if payload["schema"] != ASSESSMENT_SCHEMA:
        raise ContractError(f"Unsupported assessment schema: {payload['schema']}")
    verdict = payload["verdict"]
    if verdict not in ("graded", "ungraded"):
        raise ContractError(f"Unsupported assessment verdict: {verdict}")
    # "ungraded" means the last presentation's reply was too sparse/incomplete to judge recall from
    # -- no FSRS rating was produced, and none should be: the caller is expected to leave scheduling
    # untouched rather than treat an interrupted answer as a failed one.
    if verdict == "graded":
        if not payload.get("scheduling_signal"):
            raise ContractError("A graded assessment must include a scheduling_signal")
        validate_scheduling_signal(payload["scheduling_signal"])
    elif payload.get("scheduling_signal"):
        raise ContractError("An ungraded assessment must not include a scheduling_signal")
    confidence = payload["confidence"]
    if not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
        raise ContractError("Assessment confidence must be between 0 and 1")
    return payload


def validate_schedule_decision(payload: Dict[str, Any]) -> Dict[str, Any]:
    required = [
        "schema",
        "decision_id",
        "assessment_id",
        "concept_id",
        "scheduler",
        "scheduler_config_revision",
        "previous_state",
        "next_state",
        "next_due_at",
        "decided_at",
    ]
    _require(payload, required, "schedule decision")
    if payload["schema"] != SCHEDULE_DECISION_SCHEMA:
        raise ContractError(f"Unsupported schedule decision schema: {payload['schema']}")
    return payload


def validate_tutor_grade(payload: Dict[str, Any]) -> Dict[str, Any]:
    required = [
        "schema",
        "grade_id",
        "presentation_id",
        "session_id",
        "concept_id",
        "question_id",
        "rating",
        "label",
        "rationale_markdown",
        "created_at",
        "provenance",
    ]
    _require(payload, required, "tutor grade")
    if payload["schema"] != TUTOR_GRADE_SCHEMA:
        raise ContractError(f"Unsupported tutor grade schema: {payload['schema']}")
    rating = payload["rating"]
    if type(rating) is not int or rating not in RATING_LABELS:
        raise ContractError(f"Unsupported rating: {rating}")
    label = payload["label"]
    expected = RATING_LABELS[rating]
    if label != expected:
        raise ContractError(f"Rating label mismatch: expected {expected}, got {label}")
    return payload


def validate_prepared_question(payload: Dict[str, Any]) -> Dict[str, Any]:
    required = [
        "schema",
        "question_id",
        "primary_concept_id",
        "secondary_concept_ids",
        "user_question_markdown",
        "hidden_reference_answer",
        "hidden_rubric",
        "tested_aspect",
        "variation_type",
        "source_revision",
        "provenance",
        "created_at",
    ]
    _require(payload, required, "prepared question")
    if payload["schema"] != PREPARED_QUESTION_SCHEMA:
        raise ContractError(f"Unsupported prepared question schema: {payload['schema']}")
    if not payload["primary_concept_id"]:
        raise ContractError("Prepared question must have one primary concept")
    return payload


def validate_concept_draft(payload: Dict[str, Any]) -> Dict[str, Any]:
    required = ["schema", "title", "markdown", "provenance"]
    _require(payload, required, "concept draft")
    if payload["schema"] != CONCEPT_DRAFT_SCHEMA:
        raise ContractError(f"Unsupported concept draft schema: {payload['schema']}")
    if not payload["title"].strip():
        raise ContractError("Concept draft must have a non-empty title")
    return payload


def _require(payload: Dict[str, Any], keys: list, name: str) -> None:
    missing = [key for key in keys if key not in payload]
    if missing:
        raise ContractError(f"Missing {name} fields: {', '.join(missing)}")

