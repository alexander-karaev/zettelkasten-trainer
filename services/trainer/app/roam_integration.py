from typing import Dict, List, Optional

from ..dropbox_gateway import DropboxError, build_org_roam_file, dropbox_path
from ..ids import new_id
from ..org_metadata import (
    content_hash as roam_content_hash,
    extract_node_id,
    extract_outgoing_links,
    extract_title,
)
from ..service_health import DROPBOX
from . import clock
from .common import AppError


class RoamIntegrationMixin:
    """Optional org-roam and Dropbox integration.

    Everything here is inert for a user who never syncs an org-roam folder and never configures
    Dropbox: with no roam nodes indexed every query returns nothing, and with the default
    NullDropboxGateway promoting is refused and the retry queue is never filled. The core review
    flow calls in at three points only: _roam_node_is_real_file when a concept is created,
    _connected_roam_notes when a question is generated, and sync_pending_roam_dropbox_concepts
    from the worker cycle."""

    def _probe_dropbox(self) -> None:
        probe = getattr(self.dropbox, "probe", None)
        if not self.dropbox.configured or probe is None:
            self.service_health.record_success(DROPBOX)
            return
        try:
            probe()
        except DropboxError as exc:
            self.service_health.record_failure(DROPBOX, str(exc))
            return
        self.service_health.record_success(DROPBOX)

    # Indexes a batch of raw org files as roam nodes (skipping any with no `:ID:`), and re-evaluates
    # any concept/question that depended on a node whose content actually changed.
    def sync_roam_nodes(self, *, nodes: List[Dict], idempotency_key: str) -> Dict:
        return self._idempotent("sync_roam_nodes", idempotency_key, lambda: self._sync_roam_nodes(nodes))

    def _sync_roam_nodes(self, nodes: List[Dict]) -> Dict:
        indexed_node_ids = []
        affected_concept_ids = []
        for entry in nodes:
            path = entry["path"]
            content = entry["content"]
            node_id = extract_node_id(content)
            if not node_id:
                continue  # a plain .org file, not a roam node -- nothing to index
            new_hash = roam_content_hash(content)
            previous = self.store.one("SELECT * FROM roam_nodes WHERE node_id = ?", (node_id,))
            if previous and previous["content_hash"] == new_hash:
                continue  # unchanged -- no write, no impact check
            title = extract_title(content, fallback=path.rsplit("/", 1)[-1])
            links = extract_outgoing_links(content)
            node = {
                "node_id": node_id,
                "title": title,
                "file_path": path,
                "content_hash": new_hash,
                "markdown": content,
                "links": links,
            }
            self.git_writer.write_roam_node(node)
            now = clock.now()
            with self.store.connect() as conn:
                conn.execute(
                    """
                    INSERT INTO roam_nodes (node_id, title, file_path, content_hash, markdown, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(node_id) DO UPDATE SET
                        title = excluded.title,
                        file_path = excluded.file_path,
                        content_hash = excluded.content_hash,
                        markdown = excluded.markdown,
                        updated_at = excluded.updated_at
                    """,
                    (node_id, title, path, new_hash, content, now, now),
                )
                conn.execute("DELETE FROM roam_links WHERE from_node_id = ?", (node_id,))
                for target_id in links:
                    conn.execute(
                        "INSERT OR IGNORE INTO roam_links (from_node_id, to_node_id) VALUES (?, ?)",
                        (node_id, target_id),
                    )
            indexed_node_ids.append(node_id)
            if previous:  # only a genuine change can affect something already generated from it
                self._propagate_roam_node_to_concept(node_id, title, content, now)
                affected_concept_ids.extend(self._reevaluate_roam_dependents(node_id, previous, node))
        self.runtime_log.info(
            "roam.sync.completed",
            indexed_count=len(indexed_node_ids),
            affected_concept_count=len(affected_concept_ids),
        )
        return {"indexed_node_ids": indexed_node_ids, "affected_concept_ids": affected_concept_ids}

    # Flows a changed roam node's content back into its associated concept, if it has one --
    # concepts.markdown is otherwise never refreshed from the real file at all (see
    # ARCHITECTURE.md's "Known gap" note this closes). Event-sourced like any other concept edit, so
    # --rebuild-projection doesn't revert it; no separate staling call needed here since
    # _reevaluate_roam_dependents (called by the caller right after this, for the same node) already
    # stales and re-queues the concept's own active question via its self-referencing
    # concept_roam_dependencies row.
    def _propagate_roam_node_to_concept(self, node_id: str, title: str, markdown: str, now: str) -> None:
        concept = self.store.one("SELECT * FROM concepts WHERE roam_node_id = ?", (node_id,))
        if not concept:
            return
        updated = {**concept, "title": title, "markdown": markdown, "updated_at": now}
        with self.store.connect() as conn:
            conn.execute(
                "UPDATE concepts SET title = ?, markdown = ?, updated_at = ? WHERE concept_id = ?",
                (title, markdown, now, concept["concept_id"]),
            )
        self.git_writer.write_event(
            "concept_updated", {"concept": updated}, f"roam-sync:{node_id}:{now}"
        )

    # Creates a brand-new, linkless roam node carrying the concept's current title/markdown, so the
    # user can browse it alongside their real roam graph and wire up connections manually from their
    # org-roam folder. Idempotent regardless of idempotency key: a concept already promoted just
    # returns its existing roam node rather than creating a second one.
    def promote_concept_to_roam_node(self, *, concept_id: str, idempotency_key: str) -> Dict:
        return self._idempotent(
            "promote_concept_to_roam_node",
            idempotency_key,
            lambda: self._promote_concept_to_roam_node(concept_id, idempotency_key),
        )

    def _promote_concept_to_roam_node(self, concept_id: str, idempotency_key: str) -> Dict:
        concept = self._concept(concept_id)
        if concept["roam_node_id"]:
            return {"concept": concept}
        if not self.dropbox.configured:
            # Promotion locks the concept's editing in the app from this point on (see
            # _update_concept), so it must never happen with no real file for editing to hand off
            # to -- that would strand the concept uneditable everywhere, not just in this app.
            raise AppError("Promote to Roam requires Dropbox to be configured")
        node_id = new_id()
        now = clock.now()
        synced = self._attempt_roam_dropbox_sync(
            concept_id=concept_id, node_id=node_id, title=concept["title"], markdown=concept["markdown"]
        )
        node = {
            "node_id": node_id,
            "title": concept["title"],
            "file_path": dropbox_path(self.dropbox_roam_folder, node_id) if synced else f"concepts/{concept_id}.md",
            "content_hash": roam_content_hash(concept["markdown"]),
            "markdown": concept["markdown"],
            "links": [],
        }
        self.git_writer.write_roam_node(node)
        self.git_writer.write_event(
            "concept_promoted_to_roam_node",
            {"concept_id": concept_id, "roam_node_id": node_id, "promoted_at": now, "dropbox_synced": synced},
            idempotency_key,
        )
        sync_pending = not synced and self.dropbox.configured
        with self.store.connect() as conn:
            conn.execute(
                """
                INSERT INTO roam_nodes (node_id, title, file_path, content_hash, markdown, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (node_id, node["title"], node["file_path"], node["content_hash"], node["markdown"], now, now),
            )
            conn.execute(
                "UPDATE concepts SET roam_node_id = ?, roam_dropbox_sync_pending = ?, updated_at = ? WHERE concept_id = ?",
                (node_id, 1 if sync_pending else 0, now, concept_id),
            )
            conn.execute(
                "INSERT OR IGNORE INTO concept_roam_dependencies (concept_id, roam_node_id) VALUES (?, ?)",
                (concept_id, node_id),
            )
        if synced:
            # The real .org file is now confirmed to exist -- the concept's own .md (written when
            # it was first created, before promotion) is now redundant.
            self.git_writer.delete_file(
                f"concepts/{concept_id}.md", f"dedupe: remove redundant .md for promoted concept {concept_id}"
            )
        elif sync_pending:
            self.git_writer.write_event(
                "roam_dropbox_sync_queued", {"concept_id": concept_id, "queued_at": now}, f"{idempotency_key}:dropbox-queue"
            )
        self.runtime_log.info(
            "concept.promoted_to_roam_node", concept_id=concept_id, roam_node_id=node_id, dropbox_synced=synced
        )
        return {"concept": {**concept, "roam_node_id": node_id, "updated_at": now}}

    # Finds concepts/questions depending on a changed roam node (via the dependency tables, not a
    # full scan) and, for each, asks the model whether the change actually matters before staling
    # and re-queuing its question -- a cosmetic edit to a linked note shouldn't burn a regeneration.
    def _reevaluate_roam_dependents(self, node_id: str, old_node: Dict, new_node: Dict) -> List[str]:
        direct = self.store.all(
            "SELECT concept_id FROM concept_roam_dependencies WHERE roam_node_id = ?", (node_id,)
        )
        via_question = self.store.all(
            """
            SELECT DISTINCT q.concept_id
            FROM question_roam_dependencies qrd
            JOIN prepared_questions q ON q.question_id = qrd.question_id
            WHERE qrd.roam_node_id = ? AND q.state = 'active'
            """,
            (node_id,),
        )
        candidate_ids = sorted({row["concept_id"] for row in direct} | {row["concept_id"] for row in via_question})
        change_summary = (
            f"Linked note '{old_node['title']}' changed.\n\n"
            f"Old content:\n{old_node['markdown'][:800]}\n\nNew content:\n{new_node['markdown'][:800]}"
        )
        affected_concept_ids = []
        for concept_id in candidate_ids:
            concept = self._concept(concept_id)
            active_question = self._active_question(concept_id)
            result = self.gateway.generate_structured(
                role="roam_impact_check",
                messages=[
                    {"role": "system", "name": "concept_title", "content": concept["title"]},
                    {"role": "system", "name": "concept_markdown", "content": concept["markdown"]},
                    {
                        "role": "system",
                        "name": "question_reference_answer",
                        "content": (active_question or {}).get("hidden_reference_answer", ""),
                    },
                    {"role": "system", "name": "roam_change_summary", "content": change_summary},
                ],
                output_schema="trainer.roam-impact-check/v1",
                policy={"mode": "stub"},
                idempotency_key=f"roam-impact:{node_id}:{new_node['content_hash']}:{concept_id}",
            )
            self.runtime_log.info(
                "roam.impact_check.completed",
                node_id=node_id,
                concept_id=concept_id,
                affected=result.get("affected"),
            )
            if not result.get("affected"):
                continue
            now = clock.now()
            generation_batch = self._initial_generation_batch(now)
            with self.store.connect() as conn:
                conn.execute(
                    "UPDATE prepared_questions SET state = 'stale', retired_at = ? WHERE concept_id = ? AND state = 'active'",
                    (now, concept_id),
                )
                self._upsert_initial_generation_batch(conn, generation_batch, now)
                self._insert_generation_batch_concept(conn, generation_batch["batch_id"], concept_id)
            affected_concept_ids.append(concept_id)
        return affected_concept_ids

    # Loads one roam node's full content, for the Roam Viewer.
    def get_roam_node(self, node_id: str) -> Dict:
        return {"node": self._roam_node(node_id)}

    # Roam nodes with no linked concept yet -- the "No deck" rows the All Cards page merges in
    # alongside concepts, which become a concept the moment a deck is assigned (see
    # create_concept_from_roam_node). A node from promote_concept_to_roam_node is already linked
    # (concepts.roam_node_id is set there directly, even before any Dropbox sync succeeds), so it
    # correctly never shows up here.
    def list_unconverted_roam_nodes(self) -> Dict:
        rows = self.store.all(
            """
            SELECT rn.*
            FROM roam_nodes rn
            LEFT JOIN concepts c ON c.roam_node_id = rn.node_id
            WHERE c.concept_id IS NULL
            ORDER BY rn.updated_at DESC
            """
        )
        return {"roam_nodes": rows}

    # Turns an already-indexed roam node into a concept by giving it a deck -- the only way a roam
    # node becomes a concept now that direct .org-file-to-concept import is disallowed in the
    # concept panel. Feeds the node's own
    # title/markdown into the existing create path rather than duplicating its logic: _create_concept
    # independently re-derives the same node_id via extract_node_id and, finding a real .org file
    # already behind it, takes its existing no-duplicate-write branch automatically.
    def create_concept_from_roam_node(self, *, node_id: str, deck_id: str, idempotency_key: str) -> Dict:
        return self._idempotent(
            "create_concept_from_roam_node",
            idempotency_key,
            lambda: self._create_concept_from_roam_node(node_id, deck_id, idempotency_key),
        )

    def _create_concept_from_roam_node(self, node_id: str, deck_id: str, idempotency_key: str) -> Dict:
        self._deck(deck_id)
        existing = self.store.one("SELECT concept_id FROM concepts WHERE roam_node_id = ?", (node_id,))
        if existing:
            return self._assign_concept_to_deck(existing["concept_id"], deck_id, idempotency_key)
        node = self._roam_node(node_id)
        return self._create_concept(deck_id, node["title"], node["markdown"], idempotency_key)

    def _roam_node(self, node_id: str) -> Dict:
        node = self.store.one("SELECT * FROM roam_nodes WHERE node_id = ?", (node_id,))
        if not node:
            raise AppError("Roam node not found")
        return node

    # True only for a node backed by a real, already-existing .org file (imported via sync/"Choose
    # Folder") -- never for one created by promote_concept_to_roam_node, which hardcodes its
    # file_path to the internal concepts/<id>.md pattern since no real file exists yet at that
    # point. Real org-roam paths always end in .org; this internal one never does.
    def _roam_node_is_real_file(self, node_id: Optional[str]) -> bool:
        if not node_id:
            return False
        node = self.store.one("SELECT file_path FROM roam_nodes WHERE node_id = ?", (node_id,))
        return bool(node) and node["file_path"].endswith(".org")

    # Tries the Dropbox write immediately; returns whether it actually succeeded.
    # Never raises -- a failure, or Dropbox simply not being configured, just means the caller's
    # existing fallback (keep the internal fake-path node, or leave roam_dropbox_sync_pending set)
    # stays in effect. Rebuilding org content fresh from the given title/markdown on every call
    # (rather than caching it) is what lets a later retry naturally pick up the latest edit.
    def _attempt_roam_dropbox_sync(self, *, concept_id: str, node_id: str, title: str, markdown: str) -> bool:
        if not self.dropbox.configured or not self.dropbox_roam_folder:
            return False
        content = build_org_roam_file(node_id, title, markdown)
        path = dropbox_path(self.dropbox_roam_folder, node_id)
        try:
            self.dropbox.upload(path, content)
        except DropboxError as exc:
            self.runtime_log.error("roam.dropbox_sync.failed", exc, concept_id=concept_id, node_id=node_id)
            self.service_health.record_failure(DROPBOX, str(exc))
            return False
        self.service_health.record_success(DROPBOX)
        self.runtime_log.info("roam.dropbox_sync.succeeded", concept_id=concept_id, node_id=node_id, path=path)
        return True

    # Called exactly once a Dropbox upload has actually succeeded for a roam node: the cached
    # roam_nodes row should point at the real path from now on (not the internal fake-path
    # placeholder), so _roam_node_is_real_file recognizes it on every future edit.
    def _apply_successful_roam_dropbox_sync(self, conn, node_id: str) -> None:
        real_path = dropbox_path(self.dropbox_roam_folder, node_id)
        conn.execute("UPDATE roam_nodes SET file_path = ? WHERE node_id = ?", (real_path, node_id))

    # Loads every node and edge within `radius` hops of a node, for progressively loading the
    # graph view as the user zooms out (a larger radius re-fetches and the viewer merges the
    # result into its existing layout rather than restarting it). Capped so a request can't pull in
    # an entire large graph at once.
    def get_roam_node_graph(self, node_id: str, radius: int = 1) -> Dict:
        self._roam_node(node_id)
        radius = max(1, min(radius, 4))
        visited = {node_id}
        frontier = {node_id}
        for _ in range(radius):
            if not frontier:
                break
            placeholders = ",".join("?" for _ in frontier)
            rows = self.store.all(
                f"""
                SELECT from_node_id, to_node_id FROM roam_links
                WHERE from_node_id IN ({placeholders}) OR to_node_id IN ({placeholders})
                """,
                (*frontier, *frontier),
            )
            next_frontier = {
                candidate
                for row in rows
                for candidate in (row["from_node_id"], row["to_node_id"])
                if candidate not in visited
            }
            visited |= next_frontier
            frontier = next_frontier
        placeholders = ",".join("?" for _ in visited)
        nodes = self.store.all(
            f"SELECT node_id, title FROM roam_nodes WHERE node_id IN ({placeholders})",
            tuple(visited),
        )
        edges = self.store.all(
            f"""
            SELECT DISTINCT from_node_id, to_node_id FROM roam_links
            WHERE from_node_id IN ({placeholders}) AND to_node_id IN ({placeholders})
            """,
            (*visited, *visited),
        )
        return {
            "nodes": [{"node_id": n["node_id"], "title": n["title"]} for n in nodes],
            "edges": [{"from": e["from_node_id"], "to": e["to_node_id"]} for e in edges],
        }

    # Drains the retry queue: for every concept still marked pending, re-reads its
    # CURRENT title/markdown (not a frozen snapshot from whenever it first failed) and retries the
    # Dropbox write. A no-op loop if Dropbox isn't configured at all, or nothing is pending.
    def sync_pending_roam_dropbox_concepts(self) -> Dict:
        if not self.dropbox.configured:
            return {"resolved_concept_ids": []}
        pending = self.store.all(
            "SELECT concept_id, roam_node_id, title, markdown FROM concepts WHERE roam_dropbox_sync_pending = 1"
        )
        resolved = []
        for row in pending:
            synced = self._attempt_roam_dropbox_sync(
                concept_id=row["concept_id"], node_id=row["roam_node_id"], title=row["title"], markdown=row["markdown"]
            )
            if not synced:
                continue
            now = clock.now()
            self.git_writer.write_event(
                "roam_dropbox_sync_resolved",
                {"concept_id": row["concept_id"], "roam_node_id": row["roam_node_id"], "resolved_at": now},
                f"roam-dropbox-retry-{row['concept_id']}-{now}",
            )
            with self.store.connect() as conn:
                conn.execute(
                    "UPDATE concepts SET roam_dropbox_sync_pending = 0 WHERE concept_id = ?", (row["concept_id"],)
                )
                self._apply_successful_roam_dropbox_sync(conn, row["roam_node_id"])
            self.git_writer.delete_file(
                f"concepts/{row['concept_id']}.md",
                f"dedupe: remove redundant .md for org-backed concept {row['concept_id']}",
            )
            resolved.append(row["concept_id"])
        return {"resolved_concept_ids": resolved}

    # One-time backward migration for the no-duplication rule: a concept imported
    # before this rule existed still has a redundant concepts/<id>.md sitting alongside its real
    # .org file. Only ever touches concepts whose roam node is backed by a real file already --
    # a *promoted* concept's internal, fake-path node is deliberately left alone (see
    # _roam_node_is_real_file), since removing its .md before the Dropbox-sync mechanism exists
    # would leave it with no live, reachable copy of its content at all.
    def dedupe_org_backed_concept_files(self) -> Dict:
        candidates = self.store.all(
            """
            SELECT c.concept_id, c.roam_node_id FROM concepts c
            JOIN roam_nodes n ON n.node_id = c.roam_node_id
            WHERE n.file_path LIKE '%.org'
            """
        )
        removed = []
        for row in candidates:
            revision = self.git_writer.delete_file(
                f"concepts/{row['concept_id']}.md",
                f"dedupe: remove redundant .md for org-backed concept {row['concept_id']}",
            )
            removed.append(row["concept_id"])
            self.runtime_log.info(
                "concept.redundant_md_removed",
                concept_id=row["concept_id"],
                roam_node_id=row["roam_node_id"],
                source_revision=revision,
            )
        return {"removed_concept_ids": removed}

    # One-time backward migration, the other half of the backward-compat story: a
    # concept promoted before the Dropbox mechanism existed still has an internal, fake-path roam
    # node and its original .md. Unlike dedupe_org_backed_concept_files above, this can't just
    # remove the .md -- there's no real .org file to confirm yet, so it has to attempt the sync
    # first. Separate from sync_pending_roam_dropbox_concepts (the routine retry drain) because
    # these concepts predate roam_dropbox_sync_pending entirely and would never be found by it.
    def migrate_promoted_concepts_to_dropbox(self) -> Dict:
        if not self.dropbox.configured:
            return {"synced_concept_ids": [], "still_pending_concept_ids": []}
        candidates = self.store.all(
            """
            SELECT c.concept_id, c.roam_node_id, c.title, c.markdown FROM concepts c
            JOIN roam_nodes n ON n.node_id = c.roam_node_id
            WHERE n.file_path NOT LIKE '%.org'
            """
        )
        synced, still_pending = [], []
        for row in candidates:
            ok = self._attempt_roam_dropbox_sync(
                concept_id=row["concept_id"], node_id=row["roam_node_id"], title=row["title"], markdown=row["markdown"]
            )
            now = clock.now()
            if ok:
                self.git_writer.write_event(
                    "roam_dropbox_sync_resolved",
                    {"concept_id": row["concept_id"], "roam_node_id": row["roam_node_id"], "resolved_at": now},
                    f"roam-dropbox-migrate-{row['concept_id']}-{now}",
                )
                with self.store.connect() as conn:
                    conn.execute(
                        "UPDATE concepts SET roam_dropbox_sync_pending = 0 WHERE concept_id = ?", (row["concept_id"],)
                    )
                    self._apply_successful_roam_dropbox_sync(conn, row["roam_node_id"])
                self.git_writer.delete_file(
                    f"concepts/{row['concept_id']}.md",
                    f"dedupe: remove redundant .md for promoted concept {row['concept_id']}",
                )
                synced.append(row["concept_id"])
            else:
                self.git_writer.write_event(
                    "roam_dropbox_sync_queued",
                    {"concept_id": row["concept_id"], "queued_at": now},
                    f"roam-dropbox-migrate-{row['concept_id']}-{now}",
                )
                with self.store.connect() as conn:
                    conn.execute(
                        "UPDATE concepts SET roam_dropbox_sync_pending = 1 WHERE concept_id = ?", (row["concept_id"],)
                    )
                still_pending.append(row["concept_id"])
        return {"synced_concept_ids": synced, "still_pending_concept_ids": still_pending}

    # 1-hop roam neighbors of a concept's own source node, if it has one -- the "connected notes"
    # context question generation can draw on without converting every linked node into a concept.
    def _connected_roam_notes(self, concept_id: str, limit: int = 5) -> List[Dict]:
        dependencies = self.store.all(
            "SELECT roam_node_id FROM concept_roam_dependencies WHERE concept_id = ?",
            (concept_id,),
        )
        notes = []
        for dependency in dependencies:
            neighbors = self.store.all(
                """
                SELECT n.node_id, n.title, n.markdown
                FROM roam_links l
                JOIN roam_nodes n ON n.node_id = l.to_node_id
                WHERE l.from_node_id = ?
                ORDER BY n.title
                LIMIT ?
                """,
                (dependency["roam_node_id"], limit),
            )
            for neighbor in neighbors:
                notes.append(
                    {
                        "node_id": neighbor["node_id"],
                        "title": neighbor["title"],
                        "excerpt": neighbor["markdown"][:400],
                    }
                )
        return notes
