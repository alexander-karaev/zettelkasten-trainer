import os
import shutil
import tempfile
from pathlib import Path

import services.trainer.runtime_log as runtime_log_module
from services.trainer.application import TrainerApp
from services.trainer.runtime_log import RuntimeLogger


class TestSandbox:
    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="b4c-test-", dir="/private/tmp"))
        self._env_keys = ["TRAINER_DB_PATH", "TRAINER_LEARNING_REPO", "TRAINER_LOG_DIR", "PYTHONPYCACHEPREFIX"]
        self._old_env = {}

    def start(self):
        self._old_env = {key: os.environ.get(key) for key in self._env_keys}
        self.apply_env()
        return self

    def cleanup(self) -> None:
        self._reset_runtime_logger()
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(str(self.root))

    def paths(self, name: str = "default") -> dict:
        base = self.root / name
        base.mkdir(parents=True, exist_ok=True)
        return {
            "db_path": base / "trainer.sqlite3",
            "repo_path": base / "learning_repo",
            "log_dir": base / "logs",
        }

    def apply_env(self, name: str = "default") -> None:
        paths = self.paths(name)
        os.environ["TRAINER_DB_PATH"] = str(paths["db_path"])
        os.environ["TRAINER_LEARNING_REPO"] = str(paths["repo_path"])
        os.environ["TRAINER_LOG_DIR"] = str(paths["log_dir"])
        os.environ["PYTHONPYCACHEPREFIX"] = str(self.root / "pycache")
        self._reset_runtime_logger()

    def env(self, name: str = "default") -> dict:
        paths = self.paths(name)
        return {
            **os.environ,
            "TRAINER_DB_PATH": str(paths["db_path"]),
            "TRAINER_LEARNING_REPO": str(paths["repo_path"]),
            "TRAINER_LOG_DIR": str(paths["log_dir"]),
            "PYTHONPYCACHEPREFIX": str(self.root / "pycache"),
            # Worker subprocesses build the app from the environment; keep them offline.
            "TRAINER_MODEL_GATEWAY": "stub",
        }

    def app(self, gateway, name: str = "default") -> TrainerApp:
        paths = self.paths(name)
        app = TrainerApp(
            str(paths["db_path"]),
            str(paths["repo_path"]),
            gateway=gateway,
            runtime_log=RuntimeLogger(str(paths["log_dir"])),
        )
        # Grade a finished session's chats inline (still after closing it), so tests needn't wait.
        app.grade_in_background = False
        return app

    def log_dir(self, name: str = "default") -> Path:
        return self.paths(name)["log_dir"]

    def _reset_runtime_logger(self) -> None:
        runtime_log_module._LOGGER = None
