from typing import Dict, List, Optional, cast

from ..domain_types import Concept, Deck
from ..ids import new_id
from ..org_metadata import extract_node_id
from . import clock
from .common import AppError


class DecksAndConceptsMixin:
    """Decks and concepts: creating, editing, (re)assigning and listing them."""

    # Creates a deck once for a client-provided idempotency key.
    def create_deck(self, *, title: str, idempotency_key: str) -> Dict:
        return self._idempotent("create_deck", idempotency_key, lambda: self._create_deck(title))

    # Deletes an empty deck once for a client-provided idempotency key.
    def delete_deck(self, *, deck_id: str, idempotency_key: str) -> Dict:
        return self._idempotent("delete_deck", idempotency_key, lambda: self._delete_deck(deck_id, idempotency_key))

    # Persists a new deck to the learning repo and SQLite projection.
    def _create_deck(self, title: str) -> Dict:
        now = clock.now()
        deck: Deck = {
            "deck_id": new_id(),
            "title": title.strip() or "Untitled deck",
            "created_at": now,
            "updated_at": now,
            "source_revision": None,
        }
        revision = self.git_writer.write_deck(deck)
        deck["source_revision"] = revision
        self.git_writer.write_event("deck_created", {"deck": deck})
        with self.store.connect() as conn:
            conn.execute(
                """
                INSERT INTO decks (deck_id, title, created_at, updated_at, source_revision)
                VALUES (?, ?, ?, ?, ?)
                """,
                (deck["deck_id"], deck["title"], deck["created_at"], deck["updated_at"], revision),
            )
        self.runtime_log.info(
            "deck.created",
            deck_id=deck["deck_id"],
            title_length=len(deck["title"]),
            source_revision=revision,
        )
        return {"deck": deck}

    # Removes a deck only when no dependent learning records exist.
    def _delete_deck(self, deck_id: str, idempotency_key: str) -> Dict:
        deck = self._deck(deck_id)
        concept_count = self.store.one(
            "SELECT COUNT(*) AS count FROM concepts WHERE deck_id = ?",
            (deck_id,),
        )["count"]
        session_count = self.store.one(
            "SELECT COUNT(*) AS count FROM review_sessions WHERE deck_id = ?",
            (deck_id,),
        )["count"]
        if concept_count or session_count:
            raise AppError("Only empty decks can be deleted")
        now = clock.now()
        self.git_writer.write_event("deck_deleted", {"deck": deck, "deleted_at": now}, idempotency_key)
        with self.store.connect() as conn:
            deleted = conn.execute("DELETE FROM decks WHERE deck_id = ?", (deck_id,))
        self.runtime_log.info(
            "deck.deleted",
            deck_id=deck_id,
            title_length=len(deck["title"]),
            rows_deleted=deleted.rowcount,
        )
        return {"deck": deck, "deleted_at": now}

    # Lists decks with their current active-question counts.
    def list_decks(self) -> Dict:
        rows = self.store.all(
            """
            SELECT d.*, COUNT(q.question_id) AS active_question_count
            FROM decks d
            LEFT JOIN concepts c ON c.deck_id = d.deck_id
            LEFT JOIN prepared_questions q ON q.concept_id = c.concept_id AND q.state = 'active'
            GROUP BY d.deck_id
            ORDER BY d.created_at
            """
        )
        for row in rows:
            row["due_count"] = self._due_count(row["deck_id"])
        return {"decks": rows}

    # Loads one deck and its concepts for the deck detail view.
    def get_deck(self, deck_id: str) -> Dict:
        deck = self._deck(deck_id)
        concepts = self.store.all("SELECT * FROM concepts WHERE deck_id = ? ORDER BY created_at", (deck_id,))
        return {"deck": deck, "concepts": concepts}

    # Creates a concept and queues its first question in the singleton initial batch. A concept
    # created with no deck_id is never scheduled for review until assign_concept_to_deck gives it one.
    def create_concept(
        self,
        *,
        deck_id: Optional[str],
        title: str,
        markdown: str,
        idempotency_key: str,
        attachments: List[Dict] = None,
    ) -> Dict:
        return self._idempotent(
            "create_concept",
            idempotency_key,
            lambda: self._create_concept(deck_id, title, markdown, idempotency_key, attachments),
        )

    # Persists a concept and records durable batch work for asynchronous first-question generation.
    def _create_concept(
        self, deck_id: Optional[str], title: str, markdown: str, idempotency_key: str, attachments: List[Dict] = None
    ) -> Dict:
        if deck_id:
            self._deck(deck_id)
        else:
            deck_id = None
        now = clock.now()
        # A concept imported from an org-roam file (one with a `:ID:` property) records its source
        # node id -- lets question generation draw on directly-linked notes and lets a later change
        # to that node (or its neighbors) find and re-evaluate this concept.
        roam_node_id = extract_node_id(markdown)
        concept: Concept = {
            "concept_id": new_id(),
            "deck_id": deck_id,
            "title": title.strip() or "Untitled concept",
            "markdown": markdown if markdown.strip() else "Stub concept body.",
            "created_at": now,
            "updated_at": now,
            "source_revision": None,
            "archived": 0,
            "roam_node_id": roam_node_id,
        }
        if self._roam_node_is_real_file(roam_node_id):
            # The real .org file already exists (it's exactly where this `:ID:` came from) --
            # writing a second, independently-maintained concepts/<id>.md copy would duplicate
            # content between .md and .org (.org always wins, no duplication). The
            # concept's content still lives in the concept_created event payload below, so a
            # --rebuild-projection is unaffected. A `:ID:` with no matching synced roam_nodes row
            # (e.g. hand-typed, never actually synced) is NOT treated as real -- see
            # _roam_node_is_real_file -- so it still gets a normal .md write, since there would
            # otherwise be no reachable copy of its content anywhere.
            revision = self.git_writer.current_revision()
        else:
            revision = self.git_writer.write_concept(concept, attachments)
        concept["source_revision"] = revision
        self.git_writer.write_event("concept_created", {"concept": concept}, idempotency_key)
        # A concept with no deck isn't reviewable yet, so it gets no initial generation batch --
        # assign_concept_to_deck queues one the moment it's actually given a deck.
        generation_batch = self._initial_generation_batch(now) if deck_id else None
        with self.store.connect() as conn:
            conn.execute(
                """
                INSERT INTO concepts
                (concept_id, deck_id, title, markdown, created_at, updated_at, source_revision, archived, roam_node_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    concept["concept_id"],
                    deck_id,
                    concept["title"],
                    concept["markdown"],
                    concept["created_at"],
                    concept["updated_at"],
                    concept["source_revision"],
                    0,
                    roam_node_id,
                ),
            )
            if roam_node_id:
                conn.execute(
                    "INSERT OR IGNORE INTO concept_roam_dependencies (concept_id, roam_node_id) VALUES (?, ?)",
                    (concept["concept_id"], roam_node_id),
                )
            if generation_batch:
                self._upsert_initial_generation_batch(conn, generation_batch, now)
                self._insert_generation_batch_concept(conn, generation_batch["batch_id"], concept["concept_id"])
        self.runtime_log.info(
            "concept.created",
            concept_id=concept["concept_id"],
            deck_id=deck_id,
            title_length=len(concept["title"]),
            markdown_length=len(concept["markdown"]),
            source_revision=revision,
        )
        if generation_batch:
            self.runtime_log.info(
                "concept.initial_generation_queued",
                concept_id=concept["concept_id"],
                batch_id=generation_batch["batch_id"],
                batch_purpose=generation_batch["purpose"],
            )
            self.git_writer.write_event(
                "generation_batch_created",
                {"batch": generation_batch, "concept_ids": [concept["concept_id"]]},
                idempotency_key,
            )
        return {"concept": concept, "generation_batch": generation_batch}

    # Moves a concept to a different deck, or to no deck at all (deck_id=None), once per idempotency
    # key. Assigning a deck to a previously-unassigned concept with no active question queues initial
    # generation for it -- the moment it becomes reviewable is the moment it's given somewhere to be
    # reviewed from.
    def assign_concept_to_deck(self, *, concept_id: str, deck_id: Optional[str], idempotency_key: str) -> Dict:
        return self._idempotent(
            "assign_concept_to_deck",
            idempotency_key,
            lambda: self._assign_concept_to_deck(concept_id, deck_id, idempotency_key),
        )

    def _assign_concept_to_deck(self, concept_id: str, deck_id: Optional[str], idempotency_key: str) -> Dict:
        concept = self._concept(concept_id)
        if deck_id:
            self._deck(deck_id)
        else:
            deck_id = None
        now = clock.now()
        self.git_writer.write_event(
            "concept_deck_assigned",
            {"concept_id": concept_id, "deck_id": deck_id, "assigned_at": now},
            idempotency_key,
        )
        generation_batch = None
        with self.store.connect() as conn:
            conn.execute(
                "UPDATE concepts SET deck_id = ?, updated_at = ? WHERE concept_id = ?",
                (deck_id, now, concept_id),
            )
            became_reviewable = deck_id is not None and concept["deck_id"] is None
            if became_reviewable:
                has_active_question = conn.execute(
                    "SELECT 1 FROM prepared_questions WHERE concept_id = ? AND state = 'active'",
                    (concept_id,),
                ).fetchone()
                if not has_active_question:
                    generation_batch = self._initial_generation_batch(now)
                    self._upsert_initial_generation_batch(conn, generation_batch, now)
                    self._insert_generation_batch_concept(conn, generation_batch["batch_id"], concept_id)
        if generation_batch:
            self.git_writer.write_event(
                "generation_batch_created",
                {"batch": generation_batch, "concept_ids": [concept_id]},
                idempotency_key,
            )
        self.runtime_log.info(
            "concept.deck_assigned",
            concept_id=concept_id,
            old_deck_id=concept["deck_id"],
            new_deck_id=deck_id,
            generation_queued=bool(generation_batch),
        )
        return {"concept": {**concept, "deck_id": deck_id, "updated_at": now}}

    # Lists every concept across all decks (including unassigned ones), for the global concepts view
    # that lets a concept be filtered and (re)assigned independent of any one deck's detail page.
    def list_concepts(self) -> Dict:
        rows = self.store.all(
            """
            SELECT c.*, d.title AS deck_title
            FROM concepts c
            LEFT JOIN decks d ON d.deck_id = c.deck_id
            ORDER BY c.created_at
            """
        )
        return {"concepts": rows}

    # Updates concept text once per idempotency key and stales old active questions.
    def update_concept(
        self, *, concept_id: str, title: str, markdown: str, idempotency_key: str, attachments: List[Dict] = None
    ) -> Dict:
        return self._idempotent(
            "update_concept",
            idempotency_key,
            lambda: self._update_concept(concept_id, title, markdown, idempotency_key, attachments),
        )

    # Writes an updated concept revision and marks current questions stale. Rejects outright once
    # the concept is org-backed (roam_node_id set at all, pending or synced) -- editing then happens
    # in Emacs/org-roam instead, flowing back in via _sync_roam_nodes. Locking at promotion rather
    # than at confirmed sync matters for offline replay specifically: _attempt_roam_dropbox_sync runs
    # synchronously inside the promote call, so a lock gated on confirmed sync would almost always
    # have already closed by the time a replayed "promote" response comes back and a queued "edit"
    # for the same concept gets replayed next -- rejecting it with no way for the user to have
    # anticipated it. Locking immediately ties the boundary to something knowable without the server
    # at all: did this device already promote this concept.
    def _update_concept(
        self, concept_id: str, title: str, markdown: str, idempotency_key: str, attachments: List[Dict] = None
    ) -> Dict:
        old = self._concept(concept_id)
        if old.get("roam_node_id"):
            raise AppError("This concept was promoted to org-roam and can only be edited there now")
        now = clock.now()
        concept: Concept = {
            **old,
            "title": title.strip() or old["title"],
            "markdown": markdown if markdown.strip() else old["markdown"],
            "updated_at": now,
        }
        revision = self.git_writer.write_concept(concept, attachments)
        concept["source_revision"] = revision
        self.git_writer.write_event("concept_updated", {"concept": concept}, idempotency_key)
        generation_batch = self._initial_generation_batch(now)
        with self.store.connect() as conn:
            concept_update = conn.execute(
                """
                UPDATE concepts
                SET title = ?, markdown = ?, updated_at = ?, source_revision = ?
                WHERE concept_id = ?
                """,
                (concept["title"], concept["markdown"], now, revision, concept_id),
            )
            staled_questions = conn.execute(
                "UPDATE prepared_questions SET state = 'stale', retired_at = ? WHERE concept_id = ? AND state = 'active'",
                (now, concept_id),
            )
            # Staling alone leaves nothing to actually regenerate the question -- queue it back into
            # the same singleton batch new concepts use, so the worker picks it up (fixes a
            # pre-existing bug: editing a concept never caused its replacement question to be
            # generated outside of a review session separately touching it).
            self._upsert_initial_generation_batch(conn, generation_batch, now)
            self._insert_generation_batch_concept(conn, generation_batch["batch_id"], concept_id)
        self.runtime_log.info(
            "concept.updated",
            concept_id=concept_id,
            deck_id=concept["deck_id"],
            old_source_revision=old.get("source_revision"),
            new_source_revision=revision,
            title_changed=concept["title"] != old["title"],
            markdown_changed=concept["markdown"] != old["markdown"],
            rows_updated=concept_update.rowcount,
        )
        self.runtime_log.info(
            "concept.active_questions_staled",
            concept_id=concept_id,
            stale_question_count=staled_questions.rowcount,
        )
        return {"concept": concept}

    # Loads a concept plus its current active question, if one exists. Includes deck_title (matching
    # list_concepts' shape) so a standalone concept-detail view can show which deck it's in -- or
    # that it isn't scheduled for review -- without a second request.
    def get_concept(self, concept_id: str) -> Dict:
        concept = self._concept(concept_id)
        deck_title = None
        if concept["deck_id"]:
            deck = self.store.one("SELECT title FROM decks WHERE deck_id = ?", (concept["deck_id"],))
            deck_title = deck["title"] if deck else None
        question = self._active_question(concept_id)
        return {"concept": {**concept, "deck_title": deck_title}, "active_question": question}

    # Fetches a deck or raises an application-level not-found error.
    def _deck(self, deck_id: str) -> Deck:
        deck = self.store.one("SELECT * FROM decks WHERE deck_id = ?", (deck_id,))
        if not deck:
            raise AppError("Deck not found")
        return cast(Deck, deck)

    # Fetches a concept or raises an application-level not-found error.
    def _concept(self, concept_id: str) -> Concept:
        concept = self.store.one("SELECT * FROM concepts WHERE concept_id = ?", (concept_id,))
        if not concept:
            raise AppError("Concept not found")
        return cast(Concept, concept)
