import sqlite3
from typing import Dict

from ..storage import dumps, loads
from . import clock
from .common import AppError, IDEMPOTENCY_NAMESPACE


class IdempotencyMixin:
    """Idempotency keys on every mutation: each public mutating method wraps its work
    in self._idempotent(operation, key, fn), so a replayed request returns the first response."""

    # Claims a mutation key in SQLite before executing, then stores its final response.
    def _idempotent(self, operation: str, key: str, fn):
        if not key:
            raise AppError("Mutation requires idempotency_key")
        stored_operation = f"{operation}:{IDEMPOTENCY_NAMESPACE}"
        self.runtime_log.info("operation.started", operation=operation, idempotency_key=key)
        if self._claim_idempotency_key(stored_operation, key):
            self.runtime_log.info("operation.claimed", operation=operation, idempotency_key=key)
        else:
            existing = self.store.one(
                "SELECT operation, status, response_json FROM idempotency_keys WHERE key = ?",
                (key,),
            )
            if existing["operation"] != stored_operation:
                self.runtime_log.error(
                    "operation.idempotency_conflict",
                    operation=operation,
                    idempotency_key=key,
                    existing_operation=existing["operation"],
                )
                raise AppError("Idempotency key was already used for a different operation")
            else:
                if existing["status"] == "succeeded":
                    self.runtime_log.info("operation.cached", operation=operation, idempotency_key=key)
                    return self._validated_cached_response(operation, loads(existing["response_json"]))
                if existing["status"] == "running":
                    self.runtime_log.info("operation.in_progress", operation=operation, idempotency_key=key)
                    raise AppError("Mutation is already in progress")
                self.runtime_log.info("operation.retrying", operation=operation, idempotency_key=key)
                self._retry_idempotency_key(key)
        try:
            response = fn()
        except Exception as exc:
            self.runtime_log.error("operation.failed", exc, operation=operation, idempotency_key=key)
            with self.store.connect() as conn:
                conn.execute(
                    """
                    UPDATE idempotency_keys
                    SET status = 'failed', error_json = ?, updated_at = ?
                    WHERE key = ?
                    """,
                    (dumps({"error": str(exc)}), clock.now(), key),
                )
            raise
        now = clock.now()
        with self.store.connect() as conn:
            conn.execute(
                """
                UPDATE idempotency_keys
                SET status = 'succeeded', response_json = ?, error_json = NULL, updated_at = ?
                WHERE key = ?
                """,
                (dumps(response), now, key),
            )
        # idempotency_keys is otherwise never touched by a --rebuild-projection (no projector branch
        # read it at all) -- so a sufficiently delayed retry of an already-succeeded pre-rebuild
        # mutation would silently re-execute instead of returning this exact cached response. Event
        # sourcing this one write closes that gap the same way every other durable write already is.
        self.git_writer.write_event(
            "idempotency_recorded", {"operation": stored_operation, "key": key, "response": response}, key
        )
        self.runtime_log.info("operation.succeeded", operation=operation, idempotency_key=key)
        return response

    # Inserts the running idempotency row; the primary key handles same-key races.
    def _claim_idempotency_key(self, operation: str, key: str) -> bool:
        now = clock.now()
        try:
            with self.store.connect() as conn:
                conn.execute(
                    """
                    INSERT INTO idempotency_keys
                    (key, operation, status, response_json, error_json, created_at, updated_at)
                    VALUES (?, ?, 'running', '{}', NULL, ?, ?)
                    """,
                    (key, operation, now, now),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    # Reopens a previously failed idempotent mutation for an explicit same-key retry.
    def _retry_idempotency_key(self, key: str) -> None:
        with self.store.connect() as conn:
            cursor = conn.execute(
                """
                UPDATE idempotency_keys
                SET status = 'running', error_json = NULL, updated_at = ?
                WHERE key = ? AND status = 'failed'
                """,
                (clock.now(), key),
            )
        if cursor.rowcount != 1:
            raise AppError("Mutation is already in progress")

    # Rejects cached responses that violate the current session response contract.
    def _validated_cached_response(self, operation: str, response: Dict) -> Dict:
        session = response.get("session") if isinstance(response, dict) else None
        if not isinstance(session, dict):
            return response
        if operation == "start_session" and session.get("session_id"):
            resumed = self.get_next(session["session_id"])
            if resumed["session"]["status"] == "active":
                return resumed
            # The cached session has since finished (e.g. on its own) -- a replayed Start
            # means "give me the deck's current session", not that finished one.
            return self._start_session(session["deck_id"], f"{session['session_id']}:restart")
        has_current = session.get("queue_counts", {}).get("has_current")
        active_item = session.get("active_item")
        if has_current and not active_item:
            raise AppError("Cached session response is missing its focused presentation")
        if active_item and not active_item.get("presentation_id"):
            raise AppError("Cached session response active item is missing its presentation id")
        return response
