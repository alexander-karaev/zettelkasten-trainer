import fcntl
import hashlib
import json
import mimetypes
import os
import shutil
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional

from .domain_types import Concept, Deck
from .ids import new_id
from .service_health import GIT_REMOTE, ServiceHealth
from .timeutils import utc_now_iso


DEFAULT_REPO_PATH = "learning_repo_dev"


class LearningRepoError(RuntimeError):
    pass


class GitWriter:
    def __init__(self, repo_path: str = None, health: Optional[ServiceHealth] = None):
        """Open or initialize the local Git-backed learning repository."""
        self.repo_path = Path(repo_path or os.environ.get("TRAINER_LEARNING_REPO", DEFAULT_REPO_PATH))
        self.repo_path.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        # Where a failed or recovered push is reported; None for the one-off
        # maintenance commands, which don't run alongside the app.
        self._health = health
        # Opt-in off-box backup to any Git host: unset by default, so local/dev usage is entirely
        # unaffected. TRAINER_LEARNING_REPO_REMOTE is always the plain URL (no embedded
        # credentials). An HTTPS remote authenticates via TRAINER_LEARNING_REPO_REMOTE_TOKEN, sent
        # as the password for TRAINER_LEARNING_REPO_REMOTE_USERNAME (default `x-token-auth`, the
        # form Bitbucket repository access tokens require; GitHub and GitLab tokens accept it too,
        # or set e.g. `oauth2` for GitLab). An SSH remote authenticates via
        # TRAINER_LEARNING_REPO_REMOTE_SSH_KEY instead. At most one of the two is normally set.
        self._remote_url = os.environ.get("TRAINER_LEARNING_REPO_REMOTE")
        self._remote_token = os.environ.get("TRAINER_LEARNING_REPO_REMOTE_TOKEN")
        self._remote_username = os.environ.get("TRAINER_LEARNING_REPO_REMOTE_USERNAME") or "x-token-auth"
        self._remote_ssh_key = os.environ.get("TRAINER_LEARNING_REPO_REMOTE_SSH_KEY")
        # Only `git init` a repo that isn't one yet. Re-running it unconditionally on every
        # GitWriter construction let two processes touching the same repo at once (e.g. the API
        # process and the worker process, which each build their own GitWriter) race on
        # .git/config's lock file and fail with "could not lock config file: File exists".
        if not (self.repo_path / ".git").exists():
            self._run(["git", "init"])
        self._ensure_dirs()
        self._ensure_readme()
        # Runs on every construction, not just a fresh repo: the worker builds a new GitWriter on
        # each invocation (every ~60s on the deployed server), so this is what turns "push on init"
        # into an ongoing periodic backup, with no separate scheduling of its own needed.
        if self._remote_url:
            self._sync_remote()

    def write_deck(self, deck: Deck) -> str:
        """Write a deck metadata file and commit it if changed."""
        body = "\n".join(
            [
                f"schema: trainer.deck/v1",
                f"id: {deck['deck_id']}",
                f"title: {deck['title']}",
                f"created_at: {deck['created_at']}",
                "",
            ]
        )
        return self.write_text(f"decks/{deck['deck_id']}/deck.yaml", body, f"deck: {deck['title']}")

    def write_concept(self, concept: Concept, attachments: Optional[List[Dict]] = None) -> str:
        """Write a concept Markdown file with front matter and commit it if changed."""
        body = "\n".join(
            [
                "---",
                "schema: trainer.concept/v1",
                f"id: {concept['concept_id']}",
                f"deck_id: {concept['deck_id']}",
                f"title: {concept['title']}",
                "tags: []",
                "links: []",
                f"roam_node_id: {concept.get('roam_node_id') or ''}",
                _attachments_yaml(attachments),
                f"created_at: {concept['created_at']}",
                "---",
                "",
                concept["markdown"],
                "",
            ]
        )
        return self.write_text(
            f"concepts/{concept['concept_id']}.md",
            body,
            f"concept: {concept['title']}",
        )

    def write_roam_node(self, node: Dict) -> str:
        """Write an indexed org-roam node (its full raw body, whether or not it's a concept)."""
        body = "\n".join(
            [
                "---",
                "schema: trainer.roam_node/v1",
                f"id: {node['node_id']}",
                f"title: {node['title']}",
                f"file_path: {node['file_path']}",
                _links_yaml(node["links"]),
                f"content_hash: {node['content_hash']}",
                "---",
                "",
                node["markdown"],
                "",
            ]
        )
        return self.write_text(
            f"roam_nodes/{node['node_id']}.md",
            body,
            f"roam node: {node['title']}",
        )

    def write_asset(self, data: bytes, media_type: str) -> Dict:
        """Write a content-addressed binary asset (e.g. an uploaded image) and commit it if new.

        Content-addressing makes this naturally idempotent: identical bytes always resolve to the
        same path, so a repeated upload of the same image is a no-op rather than a new commit.
        """
        sha256 = hashlib.sha256(data).hexdigest()
        extension = (mimetypes.guess_extension(media_type) or "").lstrip(".") or "bin"
        rel_path = f"assets/{sha256}.{extension}"
        asset = {"path": rel_path, "sha256": sha256, "media_type": media_type}
        with self._locked():
            path = self._safe_path(rel_path)
            if path.exists():
                return asset
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            self._run(["git", "add", rel_path])
            self._run(["git", "commit", "-m", f"asset: {sha256}"])
        return asset

    def read_asset(self, rel_path: str) -> bytes:
        """Read a previously written content-addressed asset's raw bytes."""
        return self._safe_path(rel_path).read_bytes()

    def write_question(self, question: Dict) -> str:
        """Write a generated question artifact and commit it if changed."""
        return self.write_json(
            f"generated/questions/{question['primary_concept_id']}/{question['question_id']}.json",
            question,
            f"question: {question['question_id']}",
        )

    def write_event(self, event_type: str, payload: Dict, idempotency_key: str = "") -> str:
        """Write one immutable learning event into the dated event log."""
        event_id = new_id()
        created_at = utc_now_iso()
        yyyy, mm, dd = created_at[:10].split("-")
        event = {
            "schema": "trainer.event/v1",
            "event_id": event_id,
            "event_type": event_type,
            "created_at": created_at,
            "idempotency_key": idempotency_key,
            "payload": payload,
        }
        return self.write_json(
            f"events/{yyyy}/{mm}/{dd}/{event_id}.json",
            event,
            f"event: {event_type}",
        )

    def write_json(self, rel_path: str, payload: Dict, message: str) -> str:
        """Serialize a JSON artifact and delegate the file write to write_text."""
        return self.write_text(
            rel_path,
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            message,
        )

    def write_text(self, rel_path: str, body: str, message: str) -> str:
        """Write text under the repo, commit staged changes, and return the revision."""
        with self._locked():
            path = self._safe_path(rel_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
            self._run(["git", "add", rel_path])
            changed = self._run(["git", "diff", "--cached", "--quiet"], check=False)
            if changed.returncode == 0:
                return self.current_revision()
            self._run(["git", "commit", "-m", message])
            return self.current_revision()

    def delete_file(self, rel_path: str, message: str) -> str:
        """Remove a file under the repo, commit if it existed, and return the revision either way."""
        with self._locked():
            path = self._safe_path(rel_path)
            if not path.exists():
                return self.current_revision()
            path.unlink()
            self._run(["git", "add", rel_path])
            self._run(["git", "commit", "-m", message])
            return self.current_revision()

    def clear(self) -> None:
        """Remove all learning repo contents and reinitialize the empty Git repo."""
        resolved = self.repo_path.resolve()
        if resolved == resolved.parent:
            raise LearningRepoError(f"Refusing to clear unsafe learning repo path: {self.repo_path}")
        for child in self.repo_path.iterdir():
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
        self.repo_path.mkdir(parents=True, exist_ok=True)
        self._run(["git", "init"])
        self._ensure_dirs()
        self._ensure_readme()
        if self._remote_url:
            self._sync_remote()

    def current_revision(self) -> str:
        """Return HEAD, or uncommitted when the repo has no commits yet."""
        result = self._run(["git", "rev-parse", "HEAD"], check=False)
        if result.returncode != 0:
            return "uncommitted"
        return result.stdout.strip()

    def _ensure_dirs(self) -> None:
        """Create the stable top-level directories used by the learning repo."""
        for rel_path in ["decks", "concepts", "events", "generated/questions", "assets", "schemas", "roam_nodes"]:
            (self.repo_path / rel_path).mkdir(parents=True, exist_ok=True)

    # Git does not track empty directories, so a freshly init'd repo has zero commits -- nothing
    # for a remote push to send yet. Committing this gives every repo a real first commit (and
    # gives anyone who opens the remote directly something more useful than a bare file tree).
    def _ensure_readme(self) -> None:
        if (self.repo_path / "README.md").exists():
            return
        self.write_text(
            "README.md",
            "\n".join(
                [
                    "# AI Trainer learning repository",
                    "",
                    "This is the canonical, Git-backed store for the AI Trainer app -- concepts, generated",
                    "questions, review events, and tutor conversation history, committed automatically by",
                    "the application. It is never edited by hand; see ARCHITECTURE.md in the main repo.",
                    "",
                    "- `decks/` -- deck metadata",
                    "- `concepts/` -- your Markdown notes",
                    "- `events/` -- an append-only log of everything that happened during review",
                    "- `generated/questions/` -- LLM-generated review questions",
                    "- `assets/` -- uploaded images, content-addressed by sha256",
                    "- `roam_nodes/` -- indexed org-roam nodes (not all are concepts)",
                    "",
                    "SQLite is a disposable projection of this repository and can always be rebuilt from it.",
                    "",
                ]
            ),
            "chore: initialize learning repository",
        )

    # The URL actually used for git commands: an HTTPS remote gets the access token injected as
    # Basic Auth creds (username:token); anything else
    # (e.g. an SSH URL) is used as-is, authenticating via TRAINER_LEARNING_REPO_REMOTE_SSH_KEY
    # instead (see _run's GIT_SSH_COMMAND).
    def _authenticated_remote_url(self) -> str:
        if self._remote_token and self._remote_url.startswith("https://"):
            return self._remote_url.replace("https://", f"https://{self._remote_username}:{self._remote_token}@", 1)
        return self._remote_url

    # Retries the backup push on demand (TrainerApp.recheck_services). A remote that's no longer
    # configured at all has nothing left to fail, so that clears any open problem too.
    def push_to_remote(self) -> None:
        if self._remote_url:
            self._sync_remote()
        elif self._health:
            self._health.record_success(GIT_REMOTE)

    # Points `origin` at the configured remote and best-effort pushes the current branch. Never
    # raises: a backup push failing (network blip, remote down, bad credentials) must never break
    # the app's own startup or any request that happens to construct a GitWriter.
    def _sync_remote(self) -> None:
        with self._lock:
            # Only the config change needs the cross-process lock; holding it through the network
            # push would make every other process's writes wait on the remote.
            with self._repo_file_lock():
                authenticated_url = self._authenticated_remote_url()
                existing = self._run(["git", "remote", "get-url", "origin"], check=False)
                if existing.returncode != 0:
                    self._run(["git", "remote", "add", "origin", authenticated_url], check=False)
                elif existing.stdout.strip() != authenticated_url:
                    self._run(["git", "remote", "set-url", "origin", authenticated_url], check=False)
            branch = self._run(["git", "symbolic-ref", "--short", "HEAD"], check=False)
            if branch.returncode != 0:
                return  # no commits yet on this branch -- nothing to push
            branch_name = branch.stdout.strip()
            pushed = self._run(["git", "push", "-u", "origin", f"HEAD:refs/heads/{branch_name}"], check=False)
            if pushed.returncode != 0:
                detail = pushed.stderr.strip() or pushed.stdout.strip()
                if self._remote_token:
                    # Modern git redacts credentials embedded in a URL it prints, but don't rely on
                    # that: this ends up in journalctl, which is visible well beyond this process.
                    detail = detail.replace(self._remote_token, "***")
                print(f"WARNING learning_repo.push_failed: {detail}", flush=True)
                if self._health:
                    self._health.record_failure(GIT_REMOTE, detail)
            elif self._health:
                self._health.record_success(GIT_REMOTE)

    # Serializes changes to the repo across threads *and* processes. The API server and every
    # worker run each have their own GitWriter on the same repo, and the thread lock alone let one
    # process's `git commit` sweep up another's staged file (leaving the other to fail with
    # "nothing to commit"), or collide on git's own index.lock.
    @contextmanager
    def _locked(self):
        with self._lock:
            with self._repo_file_lock():
                yield

    @contextmanager
    def _repo_file_lock(self):
        # Opened fresh each time rather than held open, so `clear()` deleting .git is harmless.
        with open(self.repo_path / ".git" / "b4c-write.lock", "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def _safe_path(self, rel_path: str) -> Path:
        """Resolve a repository-relative path and reject traversal outside the repo."""
        posix = PurePosixPath(rel_path)
        if posix.is_absolute() or ".." in posix.parts:
            raise LearningRepoError(f"Unsafe learning repo path: {rel_path}")
        return self.repo_path / Path(*posix.parts)

    def _run(self, args, check=True):
        """Run a Git command inside the learning repo with deterministic identity."""
        env = os.environ.copy()
        env.update(
            {
                "GIT_AUTHOR_NAME": "AI Trainer Stub",
                "GIT_AUTHOR_EMAIL": "ai-trainer-stub@example.invalid",
                "GIT_COMMITTER_NAME": "AI Trainer Stub",
                "GIT_COMMITTER_EMAIL": "ai-trainer-stub@example.invalid",
            }
        )
        if self._remote_ssh_key:
            # IdentitiesOnly so a default-location key (e.g. the deploy key used to reach this
            # server itself) never gets offered to the remote by mistake; accept-new rather than
            # outright disabling host-key checking, so a *changed* host key still fails loudly.
            env["GIT_SSH_COMMAND"] = (
                f"ssh -i {self._remote_ssh_key} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"
            )
        result = subprocess.run(
            args,
            cwd=str(self.repo_path),
            env=env,
            text=True,
            capture_output=True,
        )
        if check and result.returncode != 0:
            raise LearningRepoError(result.stderr.strip() or result.stdout.strip())
        return result


def _attachments_yaml(attachments: Optional[List[Dict]]) -> str:
    """Render a concept's attachment refs as the front-matter `attachments:` block."""
    if not attachments:
        return "attachments: []"
    lines = ["attachments:"]
    for attachment in attachments:
        lines.append(f"  - path: {attachment['path']}")
        lines.append(f"    media_type: {attachment['media_type']}")
    return "\n".join(lines)


def _links_yaml(links: List[str]) -> str:
    """Render a roam node's outgoing link ids as the front-matter `links:` block."""
    if not links:
        return "links: []"
    lines = ["links:"]
    for node_id in links:
        lines.append(f"  - {node_id}")
    return "\n".join(lines)
