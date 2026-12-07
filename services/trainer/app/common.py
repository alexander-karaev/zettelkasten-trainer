"""Names shared by several feature mixins: the app's error type, generation batch ids, and the
SQL predicates that define which presentations still need grading."""

from ..contracts import RATING_LABELS


class AppError(ValueError):
    pass


IDEMPOTENCY_NAMESPACE = "review_presentations_v1"
INITIAL_GENERATION_BATCH_ID = "initial-concepts"
# Singleton batch for immediate per-concept regeneration (manual rating, Finish Concept, Finish
# Session) -- deliberately "replacement" purpose, not the initial one: _process_batch's "initial"
# branch reuses an already-active question instead of replacing it, which is exactly wrong here.
REPLACEMENT_GENERATION_BATCH_ID = "replacement-concepts"

# A presentation is "pending tutor-only evaluation" when it was discussed with the tutor, never
# manually rated (which schedules synchronously and needs no evaluator), never given a typed
# free-text attempt, and not already folded into an earlier holistic evaluation-batch attempt.
# Takes one bound parameter: session_id.
# A presentation the user chatted about but never rated or answered -- its grade has to come from
# the chat.
_CHAT_ONLY_PRESENTATION = """
    p.status != 'manual_rated'
    AND EXISTS (SELECT 1 FROM tutor_messages m WHERE m.presentation_id = p.presentation_id)
    AND NOT EXISTS (SELECT 1 FROM review_attempts a WHERE a.presentation_id = p.presentation_id)
"""

# In an open session: not yet sent to the evaluator, or sent and the evaluation failed (so Finish
# Concept / Finish Session can try again). An attempt still 'pending' is an evaluation in flight.
_TUTOR_EVALUATION_PENDING_PREDICATE = f"""
    p.session_id = ?
    AND {_CHAT_ONLY_PRESENTATION}
    AND NOT EXISTS (
        SELECT 1 FROM review_attempt_presentations rap JOIN review_attempts a ON a.attempt_id = rap.attempt_id
        WHERE rap.presentation_id = p.presentation_id AND a.status != 'assessment_failed'
    )
"""

# In a finished session, graded in the background: anything not yet assessed. Only
# the holder of the grading lock grades these, so a 'pending' attempt here is one a crash left
# behind, not one in flight.
_CHAT_GRADING_PENDING_PREDICATE = f"""
    {_CHAT_ONLY_PRESENTATION}
    AND NOT EXISTS (
        SELECT 1 FROM review_attempt_presentations rap JOIN review_attempts a ON a.attempt_id = rap.attempt_id
        WHERE rap.presentation_id = p.presentation_id AND a.status = 'assessed'
    )
"""

# Concepts from finished sessions still waiting for their chat to be graded. They aren't due (they
# will be rescheduled by the grade) unless the grade says the chat was too thin to judge.
_CONCEPTS_AWAITING_GRADING_SQL = f"""
    SELECT DISTINCT p.concept_id, p.question_id, p.session_id
    FROM review_presentations p
    JOIN review_sessions s ON s.session_id = p.session_id
    WHERE s.status = 'completed' AND {_CHAT_GRADING_PENDING_PREDICATE}
    ORDER BY s.updated_at, p.concept_id
"""


def _rating_for_label(label: str) -> int:
    normalized = label.strip().capitalize()
    for rating, known_label in RATING_LABELS.items():
        if normalized == known_label:
            return rating
    raise AppError(f"Unsupported manual rating: {label}")
