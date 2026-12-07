import os
import subprocess
import unittest

import anthropic
import httpx
import openai

from services.trainer.dropbox_gateway import DropboxError
from services.trainer.local_gateway import DeterministicModelGateway
from services.trainer.learning_repo import GitWriter
from services.trainer.service_health import ANTHROPIC, DROPBOX, GIT_REMOTE
from tests.sandbox import TestSandbox


def _auth_error() -> anthropic.AuthenticationError:
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx.Response(401, request=request)
    return anthropic.AuthenticationError("invalid x-api-key", response=response, body=None)


class SwitchableGateway(DeterministicModelGateway):
    """The deterministic stub, plus an Anthropic-style outage that can be switched on and off."""

    def __init__(self):
        super().__init__()
        self.error = None
        self.probes = 0

    def generate_structured(self, **kwargs):
        if self.error:
            raise self.error
        return super().generate_structured(**kwargs)

    def stream_text(self, **kwargs):
        if self.error:
            raise self.error
        yield from super().stream_text(**kwargs)

    def probe(self):
        self.probes += 1
        if self.error:
            raise self.error


class FakeDropbox:
    configured = True

    def __init__(self):
        self.failing = True

    def upload(self, path, content):
        if self.failing:
            raise DropboxError("Dropbox upload failed: HTTP Error 401: Unauthorized")

    def probe(self):
        if self.failing:
            raise DropboxError("Dropbox token refresh failed: HTTP Error 400: Bad Request")


class ServiceHealthTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()
        self.addCleanup(self.sandbox.cleanup)
        self.gateway = SwitchableGateway()
        self.app = self.sandbox.app(self.gateway)
        self.deck = self.app.create_deck(title="Health", idempotency_key="deck")["deck"]

    def services(self, health=None):
        return [p["service"] for p in (health or self.app.health())["service_problems"]]

    def test_failed_generation_opens_an_anthropic_problem_that_a_recheck_clears(self):
        self.app.create_concept(deck_id=self.deck["deck_id"], title="C", markdown="Body", idempotency_key="c")
        self.gateway.error = _auth_error()
        with self.assertRaises(anthropic.AuthenticationError):
            self.app.process_generation_batches()
        [problem] = self.app.health()["service_problems"]
        self.assertEqual(problem["service"], ANTHROPIC)
        self.assertIn("invalid x-api-key", problem["error"])
        self.assertIn("ANTHROPIC_API_KEY", problem["fix"])

        # Still broken: the recheck probes again and the problem stays open.
        self.assertEqual(self.services(self.app.recheck_services()), [ANTHROPIC])
        self.gateway.error = None
        self.assertEqual(self.services(self.app.recheck_services()), [])
        self.assertEqual(self.gateway.probes, 2)

    def test_problem_is_shared_with_other_processes_using_the_same_database(self):
        self.gateway.error = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
        self.app.create_concept(deck_id=self.deck["deck_id"], title="C", markdown="Body", idempotency_key="c")
        with self.assertRaises(anthropic.APIConnectionError):
            self.app.process_generation_batches()
        # A second app on the same database (as the API server is to the worker) sees it too.
        other = self.sandbox.app(DeterministicModelGateway())
        self.assertEqual(self.services(other.health()), [ANTHROPIC])

    def test_worker_cycle_rechecks_open_problems_and_then_does_its_work(self):
        self.app.create_concept(deck_id=self.deck["deck_id"], title="C", markdown="Body", idempotency_key="c")
        self.gateway.error = _auth_error()
        with self.assertRaises(anthropic.AuthenticationError):
            self.app.evaluate_and_generate()
        self.gateway.error = None
        result = self.app.evaluate_and_generate()
        self.assertEqual(self.services(), [])
        self.assertTrue(result["generation"]["processed_batches"])

    def test_a_successful_real_call_clears_the_problem_without_a_probe(self):
        self.app.create_concept(deck_id=self.deck["deck_id"], title="C", markdown="Body", idempotency_key="c")
        self.gateway.error = _auth_error()
        with self.assertRaises(anthropic.AuthenticationError):
            self.app.process_generation_batches()
        self.gateway.error = None
        self.app.process_generation_batches()
        self.assertEqual(self.services(), [])
        self.assertEqual(self.gateway.probes, 0)

    def test_failed_tutor_stream_opens_a_problem(self):
        self.gateway.error = _auth_error()
        with self.assertRaises(anthropic.AuthenticationError):
            list(self.app.gateway.stream_text(role="tutor", messages=[], policy={}, idempotency_key="k"))
        self.assertEqual(self.services(), [ANTHROPIC])
        self.gateway.error = None
        list(self.app.gateway.stream_text(role="tutor", messages=[], policy={}, idempotency_key="k2"))
        self.assertEqual(self.services(), [])

    def test_an_openai_outage_opens_the_same_problem_naming_openai(self):
        self.gateway.provider = "openai"
        app = self.sandbox.app(self.gateway)
        request = httpx.Request("POST", "https://api.openai.com/v1/responses")
        self.gateway.error = openai.AuthenticationError(
            "Incorrect API key provided", response=httpx.Response(401, request=request), body=None
        )
        with self.assertRaises(openai.AuthenticationError):
            list(app.gateway.stream_text(role="tutor", messages=[], policy={}, idempotency_key="k"))
        [problem] = app.health()["service_problems"]
        self.assertEqual(problem["service"], ANTHROPIC)
        self.assertEqual(problem["label"], "OpenAI API")
        self.assertIn("OPENAI_API_KEY", problem["fix"])

    def test_errors_that_are_not_about_the_service_do_not_block(self):
        self.app.create_concept(deck_id=self.deck["deck_id"], title="C", markdown="Body", idempotency_key="c")
        self.gateway.error = RuntimeError("Anthropic generator response omitted required field(s)")
        with self.assertRaises(RuntimeError):
            self.app.process_generation_batches()
        self.assertEqual(self.services(), [])

    def test_failed_dropbox_upload_opens_a_problem_that_a_recheck_clears(self):
        dropbox = FakeDropbox()
        self.app.dropbox = dropbox
        self.app.dropbox_roam_folder = "/roam"
        self.assertFalse(
            self.app._attempt_roam_dropbox_sync(concept_id="c", node_id="n", title="T", markdown="M")
        )
        [problem] = self.app.health()["service_problems"]
        self.assertEqual(problem["service"], DROPBOX)
        self.assertIn("401", problem["error"])
        self.assertEqual(self.services(self.app.recheck_services()), [DROPBOX])
        dropbox.failing = False
        self.assertEqual(self.services(self.app.recheck_services()), [])

    def test_rejected_backup_push_opens_a_problem_that_clears_once_the_remote_works(self):
        remote = self.sandbox.root / "backup.git"
        os.environ["TRAINER_LEARNING_REPO_REMOTE"] = str(remote)
        self.addCleanup(os.environ.pop, "TRAINER_LEARNING_REPO_REMOTE", None)
        # The remote doesn't exist yet, so the push a GitWriter makes on construction fails.
        writer = GitWriter(str(self.app.git_writer.repo_path), health=self.app.service_health)
        [problem] = self.app.health()["service_problems"]
        self.assertEqual(problem["service"], GIT_REMOTE)
        first_failure = problem["failing_since"]

        writer.push_to_remote()  # still failing: keeps the original start time
        self.assertEqual(self.app.health()["service_problems"][0]["failing_since"], first_failure)

        subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
        writer.push_to_remote()
        self.assertEqual(self.services(), [])


if __name__ == "__main__":
    unittest.main()
