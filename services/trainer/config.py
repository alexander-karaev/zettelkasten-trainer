import os
from pathlib import Path
from typing import Iterable, Optional

from .dropbox_gateway import DropboxApiGateway, DropboxGateway, NullDropboxGateway
from .local_gateway import DeterministicModelGateway
from .model_gateway import ModelGateway
from .anthropic_gateway import AnthropicModelGateway
from .openai_gateway import OpenAIModelGateway


def load_local_env(paths: Iterable[Path] = None) -> None:
    """Load local .env files without overriding already-exported variables.

    Called once, by each process entry point (services/api/server.py and
    services/worker/run_worker.py main()). The *_from_env helpers below only read os.environ, so
    importing or constructing the app (as the tests do) never picks up a developer's .env."""
    root = Path(__file__).resolve().parents[2]
    candidates = list(paths) if paths is not None else [root / ".env", root / "services" / ".env"]
    for path in candidates:
        if not path.exists():
            continue
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if not key or key in os.environ:
                continue
            os.environ[key] = _clean_env_value(value)


def model_gateway_from_env() -> ModelGateway:
    """Build the configured model gateway: real Claude by default. The deterministic stub is for
    tests and trying the app without a key, and only runs when asked for by name."""
    gateway = os.environ.get("TRAINER_MODEL_GATEWAY", "anthropic").strip().lower()
    if gateway in {"stub", "local", "deterministic"}:
        return DeterministicModelGateway()
    if gateway in {"anthropic", "claude"}:
        return AnthropicModelGateway(
            model=os.environ.get("TRAINER_ANTHROPIC_MODEL"),
            api_key=os.environ.get("ANTHROPIC_API_KEY"),
        )
    if gateway in {"openai", "gpt"}:
        return OpenAIModelGateway(
            model=os.environ.get("TRAINER_OPENAI_MODEL"),
            api_key=os.environ.get("OPENAI_API_KEY"),
        )
    raise ValueError(f"Unsupported TRAINER_MODEL_GATEWAY: {gateway}")


def dropbox_gateway_from_env() -> DropboxGateway:
    """Build the configured Dropbox gateway; default to the no-op null gateway,
    so a user who never sets these up is completely unaffected -- promote/edit never attempts a
    sync or queues a retry when this is the null gateway."""
    refresh_token = os.environ.get("TRAINER_DROPBOX_REFRESH_TOKEN")
    client_id = os.environ.get("TRAINER_DROPBOX_CLIENT_ID")
    client_secret = os.environ.get("TRAINER_DROPBOX_CLIENT_SECRET")
    if not (refresh_token and client_id and client_secret):
        return NullDropboxGateway()
    return DropboxApiGateway(refresh_token=refresh_token, client_id=client_id, client_secret=client_secret)


def dropbox_roam_folder_from_env() -> Optional[str]:
    return os.environ.get("TRAINER_DROPBOX_ROAM_FOLDER")


def _clean_env_value(value: str) -> str:
    cleaned = value.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {"'", '"'}:
        return cleaned[1:-1]
    return cleaned


def scheduler_settings_from_env() -> dict:
    """Load the single deterministic scheduling policy used by every deck."""
    retention = float(os.environ.get("TRAINER_SCHEDULER_DESIRED_RETENTION", "0.9"))
    if not 0 < retention < 1:
        raise ValueError("TRAINER_SCHEDULER_DESIRED_RETENTION must be between 0 and 1")
    fuzz = os.environ.get("TRAINER_SCHEDULER_ENABLE_FUZZ", "false").strip().lower()
    if fuzz not in {"false", "0"}:
        raise ValueError("TRAINER_SCHEDULER_ENABLE_FUZZ must be false for deterministic scheduling")
    return {"desired_retention": retention, "enable_fuzzing": False}
