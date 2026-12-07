import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path

from tests.sandbox import TestSandbox


ROOT = Path(__file__).resolve().parents[1]


class StorageSchemaTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()

    def tearDown(self):
        self.sandbox.cleanup()

    # Ensures the worker rebuild script replaces old projection tables with checked schema tables.
    def test_rebuild_script_recreates_projection_tables_with_status_checks(self):
        paths = self.sandbox.paths("rebuild")
        db_path = paths["db_path"]

        with sqlite3.connect(str(db_path)) as conn:
            conn.execute(
                """
                CREATE TABLE review_sessions (
                  session_id TEXT PRIMARY KEY,
                  deck_id TEXT NOT NULL,
                  status TEXT NOT NULL,
                  created_at TEXT NOT NULL,
                  updated_at TEXT NOT NULL,
                  queue_state_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                INSERT INTO review_sessions
                (session_id, deck_id, status, created_at, updated_at, queue_state_json)
                VALUES ('old-session', 'old-deck', 'paused', 'now', 'now', '{}')
                """
            )
            self.add_stale_question_generation_job_table(conn)

        env = self.sandbox.env("rebuild")
        result = subprocess.run(
            [sys.executable, "services/worker/run_worker.py", "--rebuild-projection"],
            cwd=str(ROOT),
            env=env,
            text=True,
            capture_output=True,
        )

        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        with sqlite3.connect(str(db_path)) as conn:
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO review_sessions
                    (session_id, deck_id, status, created_at, updated_at, queue_state_json)
                    VALUES ('bad-session', 'bad-deck', 'paused', 'now', 'now', '{}')
                    """
                )

    # Ensures the worker clear command empties every table while leaving schema in place.
    def test_clear_db_script_deletes_all_table_rows(self):
        paths = self.sandbox.paths("clear-db")
        db_path = paths["db_path"]
        env = self.sandbox.env("clear-db")
        subprocess.run(
            [sys.executable, "services/worker/run_worker.py", "--rebuild-projection"],
            cwd=str(ROOT),
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        with sqlite3.connect(str(db_path)) as conn:
            conn.execute(
                """
                INSERT INTO idempotency_keys
                (key, operation, status, response_json, error_json, created_at, updated_at)
                VALUES ('key-1', 'op', 'succeeded', '{}', NULL, 'now', 'now')
                """
            )
            conn.execute(
                """
                INSERT INTO decks (deck_id, title, created_at, updated_at, source_revision)
                VALUES ('deck-1', 'Deck', 'now', 'now', NULL)
                """
            )
            conn.execute(
                """
                INSERT INTO concepts
                (concept_id, deck_id, title, markdown, created_at, updated_at, source_revision, archived)
                VALUES ('concept-1', 'deck-1', 'Concept', 'body', 'now', 'now', NULL, 0)
                """
            )
            conn.execute(
                """
                INSERT INTO prepared_questions
                (question_id, concept_id, user_question_markdown, hidden_reference_answer,
                 hidden_rubric, tested_aspect, variation_type, source_revision, state,
                 retry_enqueued_at, created_at, retired_at, provenance_json, payload_json)
                VALUES ('question-1', 'concept-1', 'Q?', 'A', 'rubric', 'aspect', 'direct',
                        NULL, 'active', NULL, 'now', NULL, '{}', '{}')
                """
            )
            self.add_stale_question_generation_job_table(conn)

        result = subprocess.run(
            [sys.executable, "services/worker/run_worker.py", "--clear-db"],
            cwd=str(ROOT),
            env=env,
            text=True,
            capture_output=True,
        )

        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        with sqlite3.connect(str(db_path)) as conn:
            table_names = [
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            ]
            counts = [
                conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in table_names
            ]
        self.assertTrue(table_names)
        self.assertEqual(sum(counts), 0)

    # Ensures the full dev reset clears DB rows and reinitializes the learning repo.
    def test_clear_dev_state_script_recreates_empty_db_and_repo(self):
        paths = self.sandbox.paths("clear-dev-state")
        db_path = paths["db_path"]
        repo_path = paths["repo_path"]
        env = self.sandbox.env("clear-dev-state")
        subprocess.run(
            [sys.executable, "services/worker/run_worker.py", "--rebuild-projection"],
            cwd=str(ROOT),
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        (repo_path / "events" / "old.json").write_text("{}", encoding="utf-8")
        with sqlite3.connect(str(db_path)) as conn:
            conn.execute(
                """
                INSERT INTO idempotency_keys
                (key, operation, status, response_json, error_json, created_at, updated_at)
                VALUES ('key-1', 'op', 'succeeded', '{}', NULL, 'now', 'now')
                """
            )

        result = subprocess.run(
            [sys.executable, "services/worker/run_worker.py", "--clear-dev-state"],
            cwd=str(ROOT),
            env=env,
            text=True,
            capture_output=True,
        )

        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertTrue((repo_path / ".git").exists())
        self.assertTrue((repo_path / "events").exists())
        self.assertEqual(list((repo_path / "events").glob("**/*.json")), [])
        with sqlite3.connect(str(db_path)) as conn:
            table_names = [
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            ]
            counts = [
                conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in table_names
            ]
            columns = [
                row[1]
                for row in conn.execute("PRAGMA table_info(generation_batches)").fetchall()
            ]
        self.assertIn("purpose", columns)
        self.assertTrue(table_names)
        self.assertEqual(sum(counts), 0)

    def add_stale_question_generation_job_table(self, conn) -> None:
        conn.execute(
            """
            CREATE TABLE question_generation_jobs (
              job_id TEXT PRIMARY KEY,
              concept_id TEXT,
              status TEXT,
              question_id TEXT,
              error_json TEXT,
              created_at TEXT,
              updated_at TEXT,
              FOREIGN KEY(concept_id) REFERENCES concepts(concept_id),
              FOREIGN KEY(question_id) REFERENCES prepared_questions(question_id)
            )
            """
        )
        existing_concept = self.first_value(conn, "concepts", "concept_id")
        existing_question = self.first_value(conn, "prepared_questions", "question_id")
        conn.execute(
            """
            INSERT INTO question_generation_jobs
            (job_id, concept_id, status, question_id, error_json, created_at, updated_at)
            VALUES ('stale-job-1', ?, 'completed', ?, NULL, 'now', 'now')
            """,
            (existing_concept, existing_question),
        )

    def first_value(self, conn, table: str, column: str):
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        if not exists:
            return None
        row = conn.execute(f"SELECT {column} FROM {table} LIMIT 1").fetchone()
        return row[0] if row else None


if __name__ == "__main__":
    unittest.main()
