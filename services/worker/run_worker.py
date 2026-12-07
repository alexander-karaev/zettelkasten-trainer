import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from services.trainer.application import TrainerApp, create_app_from_env
from services.trainer.config import load_local_env
from services.trainer.learning_repo import GitWriter
from services.trainer.projector import Projector
from services.trainer.runtime_log import RuntimeLogger, get_runtime_logger
from services.trainer.storage import Store


def _app(logger) -> TrainerApp:
    return create_app_from_env(runtime_log=logger)


def main():
    load_local_env()
    command = _command_name()
    if command == "clear_logs":
        logger = RuntimeLogger()
        logger.clear()
        result = {"cleared": True, "log_dir": str(logger.log_dir)}
        print(json.dumps(result, indent=2, sort_keys=True))
        return
    logger = get_runtime_logger()
    logger.info("worker.command.started", command=command)
    try:
        if command == "rebuild_projection":
            result = Projector(Store(), GitWriter()).rebuild()
        elif command == "clear_db":
            store = Store()
            store.clear_all_tables()
            result = {"cleared": True, "db_path": store.db_path}
        elif command == "clear_dev_state":
            store = Store()
            repo = GitWriter()
            store.clear_all_tables()
            store.recreate_learning_projection()
            repo.clear()
            result = {"cleared": True, "db_path": store.db_path, "learning_repo_path": str(repo.repo_path)}
        elif command == "dedupe_org_backed_concept_files":
            result = _app(logger).dedupe_org_backed_concept_files()
        elif command == "process_evaluation_batches":
            result = _app(logger).process_evaluation_batches()
        elif command == "process_generation_batches":
            result = _app(logger).process_generation_batches()
        elif command == "sync_pending_roam_dropbox_concepts":
            result = _app(logger).sync_pending_roam_dropbox_concepts()
        elif command == "migrate_promoted_concepts_to_dropbox":
            result = _app(logger).migrate_promoted_concepts_to_dropbox()
        else:
            result = _app(logger).evaluate_and_generate()
    except Exception as exc:
        logger.error("worker.command.failed", exc, command=command)
        raise
    logger.info("worker.command.succeeded", command=command, result=result)
    print(json.dumps(result, indent=2, sort_keys=True))


def _command_name() -> str:
    if "--rebuild-projection" in sys.argv:
        return "rebuild_projection"
    if "--clear-db" in sys.argv:
        return "clear_db"
    if "--clear-dev-state" in sys.argv:
        return "clear_dev_state"
    if "--clear-logs" in sys.argv:
        return "clear_logs"
    if "--dedupe-org-concepts" in sys.argv:
        return "dedupe_org_backed_concept_files"
    if "--sync-roam-dropbox" in sys.argv:
        return "sync_pending_roam_dropbox_concepts"
    if "--migrate-promoted-to-dropbox" in sys.argv:
        return "migrate_promoted_concepts_to_dropbox"
    if "--evaluate-only" in sys.argv:
        return "process_evaluation_batches"
    if "--generate-only" in sys.argv:
        return "process_generation_batches"
    return "evaluate_and_generate"


if __name__ == "__main__":
    main()
