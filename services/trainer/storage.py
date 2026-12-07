import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterable, Optional


DEFAULT_DB_PATH = "data/trainer.sqlite3"
DATABASE_SCHEMA_PATH = Path(__file__).with_name("schema.sql")
PROJECTION_TABLES = [
    "evaluation_batch_concepts",
    "evaluation_batches",
    "generation_batch_concepts",
    "generation_batches",
    "schedule_decisions",
    "assessments",
    "review_attempt_presentations",
    "review_attempts",
    "tutor_grades",
    "tutor_jobs",
    "tutor_messages",
    "message_attachments",
    "concept_chat_jobs",
    "concept_chat_messages",
    "concept_chats",
    "review_presentations",
    "review_sessions",
    "question_roam_dependencies",
    "concept_roam_dependencies",
    "roam_links",
    "roam_nodes",
    "prepared_questions",
    "concepts",
    "decks",
    "projection_checkpoints",
]
STALE_PROJECTION_TABLES = [
    "question_generation_jobs",
]
ALL_TABLES = ["idempotency_keys", *STALE_PROJECTION_TABLES, *PROJECTION_TABLES]


class Store:
    def __init__(self, db_path: str = None):
        self.db_path = db_path or os.environ.get("TRAINER_DB_PATH", DEFAULT_DB_PATH)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def initialize(self) -> None:
        with self.connect() as conn:
            self._ensure_columns_if_table_exists(
                conn,
                "review_attempts",
                {
                    "idempotency_key": "TEXT",
                },
            )
            # Must run before the schema script below, which adds a partial unique index on
            # concept_chats(status) WHERE status = 'active'. Before that index
            # existed, nothing ever archived a chat, so a pre-existing install can have many
            # 'active' rows -- creating the index against that would fail outright. Keep only the
            # most recently updated one active; the rest become ordinary archived history.
            self._archive_duplicate_active_concept_chats_if_table_exists(conn)
            conn.executescript(DATABASE_SCHEMA_PATH.read_text(encoding="utf-8"))
            self._ensure_columns(
                conn,
                "review_sessions",
                {
                    "focused_presentation_id": "TEXT",
                },
            )
            self._ensure_columns(
                conn,
                "prepared_questions",
                {
                    "retry_enqueued_at": "TEXT",
                },
            )
            self._ensure_columns(
                conn,
                "review_attempts",
                {
                    "idempotency_key": "TEXT",
                    "presentation_id": "TEXT",
                },
            )
            self._ensure_columns(
                conn,
                "tutor_messages",
                {
                    "presentation_id": "TEXT",
                    "attachment_path": "TEXT",
                    "attachment_media_type": "TEXT",
                },
            )
            self._ensure_columns(
                conn,
                "concepts",
                {
                    "roam_node_id": "TEXT",
                    "roam_dropbox_sync_pending": "INTEGER NOT NULL DEFAULT 0",
                },
            )
            self._ensure_columns(
                conn,
                "idempotency_keys",
                {
                    "status": "TEXT NOT NULL DEFAULT 'succeeded'",
                    "error_json": "TEXT",
                    "updated_at": "TEXT NOT NULL DEFAULT 'unknown'",
                },
            )
            self._ensure_columns(
                conn,
                "concept_chats",
                {
                    "concept_id": "TEXT",
                    "editing_concept_id": "TEXT",
                },
            )

    def _archive_duplicate_active_concept_chats_if_table_exists(self, conn) -> None:
        if "concept_chats" not in self._existing_tables(conn):
            return
        conn.execute(
            """
            UPDATE concept_chats SET status = 'archived'
            WHERE status = 'active' AND chat_id NOT IN (
                SELECT chat_id FROM concept_chats WHERE status = 'active' ORDER BY updated_at DESC LIMIT 1
            )
            """
        )

    def recreate_learning_projection(self) -> None:
        with self.connect() as conn:
            for table in [*STALE_PROJECTION_TABLES, *PROJECTION_TABLES]:
                conn.execute(f"DROP TABLE IF EXISTS {table}")
            conn.executescript(DATABASE_SCHEMA_PATH.read_text(encoding="utf-8"))

    def _ensure_columns(self, conn, table: str, columns: Dict[str, str]) -> None:
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for name, definition in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

    def _ensure_columns_if_table_exists(self, conn, table: str, columns: Dict[str, str]) -> None:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        if exists:
            self._ensure_columns(conn, table, columns)

    def clear_learning_projection(self) -> None:
        self._clear_tables(PROJECTION_TABLES)

    def clear_all_tables(self) -> None:
        self._clear_tables(ALL_TABLES)

    def _clear_tables(self, tables) -> None:
        with self.connect() as conn:
            existing = self._existing_tables(conn)
            for table in tables:
                if table in existing:
                    conn.execute(f"DELETE FROM {table}")

    def _existing_tables(self, conn) -> set:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        return {row["name"] for row in rows}

    def one(self, sql: str, params: Iterable = ()) -> Optional[Dict]:
        with self.connect() as conn:
            row = conn.execute(sql, tuple(params)).fetchone()
            return row_to_dict(row)

    def all(self, sql: str, params: Iterable = ()) -> list:
        with self.connect() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
            return [row_to_dict(row) for row in rows]


def row_to_dict(row) -> Optional[Dict]:
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


def dumps(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def loads(value: str, fallback=None):
    if value is None:
        return fallback
    return json.loads(value)
