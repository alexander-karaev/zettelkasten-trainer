"""TrainerApp: the one entry point to the domain layer.

The HTTP server (services/api/server.py), the worker (services/worker/run_worker.py) and the tests
all talk to the system through a TrainerApp. Its behaviour is split by feature into the mixins
under services/trainer/app/, one file each:

    decks_and_concepts   decks and concepts: create, edit, assign, list
    review_sessions      the due queue, presentations, manual ratings, typed attempts
    offline_review       session snapshots for offline review, and merging ratings back
    tutor_chat           the streamed tutor chat on a presented question
    attachments          images/PDFs attached to chat messages
    concept_chats        the chat for drafting or editing a concept
    grading              Finish Concept / Finish Session, background grading, assessments
    question_pipeline    generation batches and the prepared questions they produce
    roam_integration     OPTIONAL: org-roam indexing and Dropbox write-back
    idempotency          idempotency keys around every mutation

This file holds only the wiring (__init__), the health/recheck endpoints, the worker's cycle, and
projection maintenance.
"""

from pathlib import Path
from typing import Dict, Optional

from .app.attachments import AttachmentsMixin
from .app.common import (  # noqa: F401 -- re-exported; callers import these from here
    IDEMPOTENCY_NAMESPACE,
    INITIAL_GENERATION_BATCH_ID,
    REPLACEMENT_GENERATION_BATCH_ID,
    AppError,
)
from .app.concept_chats import ConceptChatsMixin
from .app.decks_and_concepts import DecksAndConceptsMixin
from .app.grading import GradingMixin
from .app.idempotency import IdempotencyMixin
from .app.offline_review import OfflineReviewMixin
from .app.question_pipeline import QuestionPipelineMixin
from .app.review_sessions import ReviewSessionsMixin
from .app.roam_integration import RoamIntegrationMixin
from .app.tutor_chat import TutorChatMixin
from .config import dropbox_gateway_from_env, dropbox_roam_folder_from_env, model_gateway_from_env
from .dropbox_gateway import DropboxGateway, NullDropboxGateway
from .evaluator import Evaluator
from .generation import QuestionGenerator
from .learning_repo import GitWriter
from .model_gateway import ModelGateway
from .projector import Projector
from .runtime_log import RuntimeLogger
from .scheduler import Scheduler
from .service_health import ANTHROPIC, DROPBOX, GIT_REMOTE, GRADING, HealthTrackedGateway, ServiceHealth
from .storage import Store
from .concept_capture import ConceptCapture
from .tutor import Tutor


class TrainerApp(
    DecksAndConceptsMixin,
    ReviewSessionsMixin,
    OfflineReviewMixin,
    TutorChatMixin,
    AttachmentsMixin,
    ConceptChatsMixin,
    GradingMixin,
    QuestionPipelineMixin,
    RoamIntegrationMixin,
    IdempotencyMixin,
):
    # Wires the storage, Git repo, model, scheduling, generation, and tutor boundaries.
    def __init__(
        self,
        db_path: str = None,
        learning_repo_path: str = None,
        gateway: ModelGateway = None,
        runtime_log: RuntimeLogger = None,
        dropbox: Optional[DropboxGateway] = None,
        dropbox_roam_folder: Optional[str] = None,
    ):
        if gateway is None:
            raise AppError("TrainerApp requires an explicit ModelGateway")
        self.store = Store(db_path)
        # Open problems with Anthropic/the Git remote/Dropbox, shared with every other
        # process using this database; while any is open the frontend blocks the whole app.
        self.service_health = ServiceHealth(Path(self.store.db_path).parent / "service_health")
        self.git_writer = GitWriter(learning_repo_path, health=self.service_health)
        self.runtime_log = runtime_log or RuntimeLogger()
        self.gateway = HealthTrackedGateway(gateway, self.service_health)
        self.evaluator = Evaluator(self.gateway)
        self.generator = QuestionGenerator(self.gateway)
        self.scheduler = Scheduler()
        self.tutor = Tutor(self.gateway)
        self.concept_capture = ConceptCapture(self.gateway)
        # Optional, defaults to a no-op -- a user who never configures Dropbox is
        # completely unaffected, same principle as org-roam being opt-in.
        self.dropbox = dropbox or NullDropboxGateway()
        self.dropbox_roam_folder = dropbox_roam_folder
        self._tutor_threads = {}
        # Finish Session grades chats on a background thread; tests set this False to grade inline.
        self.grade_in_background = True
        self._concept_chat_threads = {}

    # Reports basic runtime status and the current learning repo revision.
    def health(self) -> Dict:
        pending = self.store.one("SELECT COUNT(*) AS n FROM concepts WHERE roam_dropbox_sync_pending = 1")
        return {
            "ok": True,
            "model_gateway": self.gateway.model,
            "learning_repo_revision": self.git_writer.current_revision(),
            "dropbox_configured": self.dropbox.configured,
            "pending_roam_dropbox_sync_count": pending["n"],
            "service_problems": self.service_health.problems(),
        }

    # Re-tries only the services that currently have an open problem -- never a
    # standing health check. Each probe records its own outcome, so a success unblocks the app.
    def recheck_services(self, include_grading: bool = True) -> Dict:
        problems = self.service_health.problems()
        for problem in problems:
            service = problem["service"]
            if service == ANTHROPIC:
                self.gateway.probe()
            elif service == GIT_REMOTE:
                self.git_writer.push_to_remote()
            elif service == DROPBOX:
                self._probe_dropbox()
        # After the probes, so a fixed Anthropic key is in place before grading tries again.
        if include_grading and any(problem["service"] == GRADING for problem in problems):
            self.grade_finished_sessions()
        return self.health()

    # Runs the evaluate phase before the generate phase in one call, so any concept the evaluate
    # phase newly resolves (appended into generation_batch_concepts) is picked up by generation
    # in the same invocation.
    def evaluate_and_generate(self) -> Dict:
        # The worker's ~60s cycle doubles as the recovery check for any open service problem, so a
        # fixed credential unblocks the app within a minute even if nobody presses Retry.
        if self.service_health.problems():
            self.recheck_services(include_grading=False)  # graded just below either way
        grading_result = self.grade_finished_sessions()
        evaluation_result = self.process_evaluation_batches()
        generation_result = self.process_generation_batches()
        dropbox_result = self.sync_pending_roam_dropbox_concepts()
        return {
            "grading": grading_result,
            "evaluation": evaluation_result,
            "generation": generation_result,
            "roam_dropbox_sync": dropbox_result,
        }

    # Reports the Git revision and last projection checkpoint.
    def sync_status(self) -> Dict:
        checkpoint = self.store.one("SELECT * FROM projection_checkpoints WHERE id = 1")
        return {
            "learning_repo_revision": self.git_writer.current_revision(),
            "projection_checkpoint": checkpoint,
        }

    # Rebuilds the SQLite learning projection from Git-backed events.
    def rebuild_projection(self) -> Dict:
        return Projector(self.store, self.git_writer).rebuild()


def create_app_from_env(runtime_log: Optional[RuntimeLogger] = None) -> TrainerApp:
    """Build the TrainerApp described by the environment (see README "Environment variables").
    Shared by the API server and the worker so both wire the same optional integrations."""
    return TrainerApp(
        gateway=model_gateway_from_env(),
        runtime_log=runtime_log,
        dropbox=dropbox_gateway_from_env(),
        dropbox_roam_folder=dropbox_roam_folder_from_env(),
    )
