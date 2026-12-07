"""Open problems with the external services the server depends on.

Nothing here polls. A problem is recorded only when a real operation against the service fails
(a question that couldn't be generated, a push that was rejected, an upload that errored) and is
cleared by the next operation against it that succeeds -- either real work or the narrow recovery
probe that TrainerApp.recheck_services runs only for services that currently have a problem.

State lives in one small JSON file per failing service, next to the database, rather than in
SQLite: the API process and every worker run must all see the same state, and some model calls
happen while the caller holds a SQLite write transaction, which a second connection recording the
failure would deadlock against.
"""

import json
import os
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from .timeutils import utc_now_iso

# The model provider, Anthropic or OpenAI. The id stays "anthropic" because the web app and the
# problem files already on disk use it; the label and fix name the configured provider.
ANTHROPIC = "anthropic"
# The optional off-server backup push of the learning repo, to whatever Git host
# TRAINER_LEARNING_REPO_REMOTE points at.
GIT_REMOTE = "git_remote"
DROPBOX = "dropbox"
# Not an external service, but blocks the app the same way: a finished session whose chat couldn't
# be graded leaves those concepts neither rescheduled nor due -- an inconsistency to resolve, not
# work to quietly drop.
GRADING = "grading"

_LABELS = {
    ANTHROPIC: "Anthropic API",
    GIT_REMOTE: "Learning repo backup (Git remote)",
    DROPBOX: "Dropbox",
    GRADING: "Grading a finished session",
}
_FIXES = {
    ANTHROPIC: "Check ANTHROPIC_API_KEY (and the account's credit) in the server's .env, then restart the API server.",
    GIT_REMOTE: (
        "Check TRAINER_LEARNING_REPO_REMOTE and its credentials (TRAINER_LEARNING_REPO_REMOTE_TOKEN or "
        "TRAINER_LEARNING_REPO_REMOTE_SSH_KEY) in the server's .env, then restart the API server."
    ),
    DROPBOX: "Check the TRAINER_DROPBOX_* settings in the server's .env, then restart the API server.",
    GRADING: "Press Retry to grade again (the server also retries every minute). If it keeps failing, the error above says why.",
}
# Label and fix per model provider (the gateway's `provider`), for problems recorded as ANTHROPIC.
_MODEL_PROVIDER_PROBLEMS = {
    "anthropic": (_LABELS[ANTHROPIC], _FIXES[ANTHROPIC]),
    "openai": (
        "OpenAI API",
        "Check OPENAI_API_KEY and TRAINER_OPENAI_MODEL (and the account's credit) in the server's .env, then restart the API server.",
    ),
}
_MAX_ERROR_CHARS = 500


class ServiceHealth:
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def record_failure(self, service: str, error: str, label: str = None, fix: str = None) -> None:
        existing = self._read(service)
        now = utc_now_iso()
        problem = {
            "service": service,
            "label": label or _LABELS[service],
            "error": error.strip()[:_MAX_ERROR_CHARS] or "Unknown error",
            "fix": fix or _FIXES[service],
            "failing_since": existing["failing_since"] if existing else now,
            "last_failed_at": now,
        }
        # Write-then-rename so a reader in another process never sees a half-written file.
        tmp = self._path(service).with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(problem), encoding="utf-8")
        os.replace(tmp, self._path(service))

    def record_success(self, service: str) -> None:
        self._path(service).unlink(missing_ok=True)

    def problems(self) -> List[Dict]:
        return [problem for service in _LABELS if (problem := self._read(service))]

    def _read(self, service: str) -> Optional[Dict]:
        try:
            return json.loads(self._path(service).read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return None

    def _path(self, service: str) -> Path:
        return self.directory / f"{service}.json"


def is_model_service_error(exc: BaseException) -> bool:
    """Connection failures and error responses from the Anthropic or OpenAI API -- not, e.g., a
    model reply that's missing a field, which says nothing about whether the service itself is usable."""
    try:
        import anthropic

        if isinstance(exc, anthropic.APIError):
            return True
    except ImportError:
        pass
    try:
        import openai

        return isinstance(exc, openai.APIError)
    except ImportError:
        return False


class HealthTrackedGateway:
    """Wraps a ModelGateway so every real call reports the model provider's health."""

    def __init__(self, inner, health: ServiceHealth):
        self._inner = inner
        self._health = health
        self.model = inner.model
        self._label, self._fix = _MODEL_PROVIDER_PROBLEMS.get(
            getattr(inner, "provider", None), _MODEL_PROVIDER_PROBLEMS["anthropic"]
        )

    def generate_structured(self, **kwargs) -> Dict:
        try:
            result = self._inner.generate_structured(**kwargs)
        except Exception as exc:
            self._note_failure(exc)
            raise
        self._health.record_success(ANTHROPIC)
        return result

    def stream_text(self, **kwargs) -> Iterable[Dict[str, str]]:
        try:
            yield from self._inner.stream_text(**kwargs)
        except Exception as exc:
            self._note_failure(exc)
            raise
        self._health.record_success(ANTHROPIC)

    def probe(self) -> None:
        probe = getattr(self._inner, "probe", None)
        try:
            if probe:
                probe()
        except Exception as exc:
            if is_model_service_error(exc):
                self._health.record_failure(ANTHROPIC, str(exc), self._label, self._fix)
                return
            raise
        self._health.record_success(ANTHROPIC)

    def _note_failure(self, exc: BaseException) -> None:
        if is_model_service_error(exc):
            self._health.record_failure(ANTHROPIC, str(exc), self._label, self._fix)
