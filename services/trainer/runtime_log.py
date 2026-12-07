import json
import os
import shutil
import threading
import traceback
from pathlib import Path
from typing import Any

from .timeutils import utc_now_iso


DEFAULT_LOG_DIR = ".trainer-runtime/logs"
_LOGGER = None
_LOGGER_LOCK = threading.Lock()


class RuntimeLogger:
    def __init__(self, log_dir: str = None):
        """Write structured runtime diagnostics to a configurable local log folder."""
        self.log_dir = Path(log_dir or os.environ.get("TRAINER_LOG_DIR", DEFAULT_LOG_DIR))
        self.path = self.log_dir / "trainer.jsonl"
        self._write_lock = threading.Lock()

    def info(self, event: str, **fields) -> None:
        """Record an informational runtime event."""
        self.record("info", event, **fields)

    def error(self, event: str, exc: Exception = None, **fields) -> None:
        """Record a failed runtime event, including exception details when provided."""
        if exc is not None:
            fields["error_type"] = type(exc).__name__
            fields["error"] = str(exc)
            fields["traceback"] = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        self.record("error", event, **fields)

    def record(self, level: str, event: str, **fields) -> None:
        """Append one JSONL log record."""
        self.log_dir.mkdir(parents=True, exist_ok=True)
        record = {
            "timestamp": utc_now_iso(),
            "level": level,
            "event": event,
            **fields,
        }
        line = json.dumps(_json_safe(record), sort_keys=True, separators=(",", ":"))
        with self._write_lock:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")

    def clear(self) -> None:
        """Remove all files from this logger's configured directory."""
        resolved = self.log_dir.resolve()
        if resolved == resolved.parent:
            raise RuntimeError(f"Refusing to clear unsafe log directory: {self.log_dir}")
        if not self.log_dir.exists():
            return
        for child in self.log_dir.iterdir():
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()


def get_runtime_logger() -> RuntimeLogger:
    """Return the process-wide runtime logger."""
    global _LOGGER
    with _LOGGER_LOCK:
        if _LOGGER is None:
            _LOGGER = RuntimeLogger()
        return _LOGGER


def _json_safe(value: Any):
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)
