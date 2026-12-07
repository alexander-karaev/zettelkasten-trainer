import base64
import http.client
import os
import threading
import unittest

from services.api import server as api_server
from tests.sandbox import TestSandbox
from tests.test_e2e import StubModelGateway


class QuietTrainerRequestHandler(api_server.TrainerRequestHandler):
    def log_message(self, fmt, *args):
        pass


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = TestSandbox().start()
        self.app = self.sandbox.app(StubModelGateway())
        api_server.APP = self.app
        self.server = api_server.ThreadingHTTPServer(("127.0.0.1", 0), QuietTrainerRequestHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host, self.port = self.server.server_address
        # Auth env vars are process-global and this test suite runs in one process alongside
        # every other test file, so both the starting state and the restore must be exact.
        self._original_username = os.environ.pop("TRAINER_AUTH_USERNAME", None)
        self._original_password = os.environ.pop("TRAINER_AUTH_PASSWORD", None)

    def tearDown(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()
        api_server.APP = None
        self.sandbox.cleanup()
        self._restore_env("TRAINER_AUTH_USERNAME", self._original_username)
        self._restore_env("TRAINER_AUTH_PASSWORD", self._original_password)

    def _restore_env(self, key: str, value) -> None:
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value

    def _request(self, method: str, path: str, headers: dict = None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            conn.request(method, path, headers=headers or {})
            response = conn.getresponse()
            response.read()
            return response.status, response.getheader("WWW-Authenticate")
        finally:
            conn.close()

    def _basic_auth_header(self, username: str, password: str) -> dict:
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        return {"Authorization": f"Basic {token}"}

    def test_requests_pass_through_unauthenticated_when_auth_env_vars_are_unset(self):
        status, _ = self._request("GET", "/api/health")
        self.assertEqual(status, 200)

    def test_missing_credentials_are_rejected_once_auth_is_configured(self):
        os.environ["TRAINER_AUTH_USERNAME"] = "alice"
        os.environ["TRAINER_AUTH_PASSWORD"] = "s3cret"
        status, www_authenticate = self._request("GET", "/api/health")
        self.assertEqual(status, 401)
        self.assertIn("Basic", www_authenticate)

    def test_wrong_credentials_are_rejected(self):
        os.environ["TRAINER_AUTH_USERNAME"] = "alice"
        os.environ["TRAINER_AUTH_PASSWORD"] = "s3cret"
        status, _ = self._request("GET", "/api/health", self._basic_auth_header("alice", "wrong"))
        self.assertEqual(status, 401)

    def test_correct_credentials_are_accepted(self):
        os.environ["TRAINER_AUTH_USERNAME"] = "alice"
        os.environ["TRAINER_AUTH_PASSWORD"] = "s3cret"
        status, _ = self._request("GET", "/api/health", self._basic_auth_header("alice", "s3cret"))
        self.assertEqual(status, 200)

    def test_static_assets_are_also_gated(self):
        os.environ["TRAINER_AUTH_USERNAME"] = "alice"
        os.environ["TRAINER_AUTH_PASSWORD"] = "s3cret"
        status, _ = self._request("GET", "/")
        self.assertEqual(status, 401)


if __name__ == "__main__":
    unittest.main()
