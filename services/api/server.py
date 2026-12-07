import base64
import hmac
import json
import mimetypes
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import Optional
from urllib.parse import parse_qs, urlparse

from services.trainer.application import AppError, TrainerApp, create_app_from_env
from services.trainer.config import load_local_env, model_gateway_from_env
from services.trainer.learning_repo import LearningRepoError
from services.trainer.runtime_log import get_runtime_logger


APP = None
_APP_LOCK = threading.Lock()


def get_app() -> TrainerApp:
    # ThreadingHTTPServer dispatches each request on its own thread, so the first two requests to
    # ever reach a freshly started server can both observe APP as None before either finishes
    # constructing one. TrainerApp's GitWriter runs `git init` on every construction, and two
    # concurrent `git init` calls against the same repo race on .git/config's lock file -- the
    # loser's request fails with "could not lock config file: File exists". The lock here makes
    # the check-then-construct atomic so only one TrainerApp (and one `git init`) is ever created.
    global APP
    if APP is None:
        with _APP_LOCK:
            if APP is None:
                APP = create_app_from_env()
    return APP


class TrainerRequestHandler(BaseHTTPRequestHandler):
    server_version = "AITrainerStub/0.1"

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def log_message(self, fmt, *args):
        print("%s - - [%s] %s" % (self.client_address[0], self.log_date_time_string(), fmt % args))

    def _dispatch(self, method: str):
        started = time.perf_counter()
        parsed = urlparse(self.path)
        parts = [part for part in parsed.path.split("/") if part]
        self._last_status = None
        get_runtime_logger().info(
            "api.request.started",
            method=method,
            path=parsed.path,
            client_address=self.client_address[0],
        )
        try:
            if not self._authenticated():
                result = self._unauthorized()
            elif parts and parts[0] == "api":
                result = self._api(method, parts[1:])
            elif method == "GET":
                result = self._static(parsed.path)
            else:
                result = self._json(404, {"error": "Not found"})
        except AppError as exc:
            self._log_error(method, parsed.path, 400, exc)
            result = self._json(400, {"error": str(exc)})
        except Exception as exc:
            self._log_error(method, parsed.path, 500, exc)
            result = self._json(500, {"error": str(exc)})
        get_runtime_logger().info(
            "api.request.finished",
            method=method,
            path=parsed.path,
            status=self._last_status,
            duration_ms=round((time.perf_counter() - started) * 1000, 3),
        )
        return result

    def _api(self, method: str, parts: list):
        app = get_app()
        body = self._read_json()
        if method == "GET" and parts == ["health"]:
            return self._json(200, app.health())
        if method == "POST" and parts == ["health", "recheck"]:
            return self._json(200, app.recheck_services())
        if method == "GET" and parts == ["decks"]:
            return self._json(200, app.list_decks())
        if method == "POST" and parts == ["decks"]:
            return self._json(201, app.create_deck(title=body.get("title", ""), idempotency_key=body.get("idempotency_key", "")))
        if method == "GET" and len(parts) == 2 and parts[0] == "decks":
            return self._json(200, app.get_deck(parts[1]))
        if method == "DELETE" and len(parts) == 2 and parts[0] == "decks":
            return self._json(200, app.delete_deck(deck_id=parts[1], idempotency_key=body.get("idempotency_key", "")))
        if method == "POST" and len(parts) == 3 and parts[0] == "decks" and parts[2] == "sessions":
            return self._json(201, app.start_session(deck_id=parts[1], idempotency_key=body.get("idempotency_key", "")))
        if method == "POST" and parts == ["offline-sessions"]:
            return self._json(200, app.sync_offline_sessions())
        if method == "POST" and len(parts) == 3 and parts[0] == "decks" and parts[2] == "offline-ratings":
            return self._json(
                200,
                app.rate_offline_question(
                    deck_id=parts[1],
                    question_id=body.get("question_id", ""),
                    label=body.get("label", ""),
                    idempotency_key=body.get("idempotency_key", ""),
                    session_id=body.get("session_id") or None,
                    based_on_attempts=body.get("based_on_attempts"),
                ),
            )
        if method == "POST" and parts == ["concepts"]:
            return self._json(
                201,
                app.create_concept(
                    deck_id=body.get("deck_id") or None,
                    title=body.get("title", ""),
                    markdown=body.get("markdown", ""),
                    idempotency_key=body.get("idempotency_key", ""),
                    attachments=body.get("attachments") or None,
                ),
            )
        if method == "GET" and parts == ["concepts"]:
            return self._json(200, app.list_concepts())
        if method == "GET" and len(parts) == 2 and parts[0] == "concepts":
            return self._json(200, app.get_concept(parts[1]))
        if method == "POST" and len(parts) == 3 and parts[0] == "concepts" and parts[2] == "assign-deck":
            return self._json(
                200,
                app.assign_concept_to_deck(
                    concept_id=parts[1],
                    deck_id=body.get("deck_id") or None,
                    idempotency_key=body.get("idempotency_key", ""),
                ),
            )
        if method == "PUT" and len(parts) == 2 and parts[0] == "concepts":
            return self._json(
                200,
                app.update_concept(
                    concept_id=parts[1],
                    title=body.get("title", ""),
                    markdown=body.get("markdown", ""),
                    idempotency_key=body.get("idempotency_key", ""),
                    attachments=body.get("attachments") or None,
                ),
            )
        if method == "POST" and len(parts) == 3 and parts[0] == "concepts" and parts[2] == "promote-to-roam-node":
            return self._json(
                200,
                app.promote_concept_to_roam_node(
                    concept_id=parts[1],
                    idempotency_key=body.get("idempotency_key", ""),
                ),
            )
        if method == "POST" and len(parts) == 3 and parts[0] == "concepts" and parts[2] == "edit-chat":
            return self._json(
                201,
                app.start_concept_edit_chat(
                    concept_id=parts[1],
                    presentation_id=body.get("presentation_id") or None,
                    idempotency_key=body.get("idempotency_key", ""),
                ),
            )
        if method == "GET" and len(parts) == 2 and parts[0] == "sessions":
            return self._json(200, app.get_session(parts[1]))
        if method == "GET" and len(parts) == 3 and parts[0] == "sessions" and parts[2] == "next":
            return self._json(405, {"error": "Use POST with an idempotency_key to advance a session"})
        if method == "POST" and len(parts) == 3 and parts[0] == "sessions" and parts[2] == "next":
            return self._json(200, app.advance_session(session_id=parts[1], idempotency_key=body.get("idempotency_key", "")))
        if method == "POST" and len(parts) == 3 and parts[0] == "sessions" and parts[2] == "show-answer":
            return self._json(200, app.show_answer(session_id=parts[1], idempotency_key=body.get("idempotency_key", "")))
        if method == "POST" and len(parts) == 3 and parts[0] == "sessions" and parts[2] == "ratings":
            return self._json(
                201,
                app.rate_focused_presentation(
                    session_id=parts[1],
                    label=body.get("label", ""),
                    idempotency_key=body.get("idempotency_key", ""),
                    presentation_id=body.get("presentation_id") or None,
                ),
            )
        if method == "POST" and len(parts) == 3 and parts[0] == "sessions" and parts[2] == "focus":
            return self._json(
                200,
                app.focus_presentation(
                    session_id=parts[1],
                    presentation_id=body.get("presentation_id", ""),
                    idempotency_key=body.get("idempotency_key", ""),
                ),
            )
        if method == "POST" and len(parts) == 3 and parts[0] == "sessions" and parts[2] == "attempts":
            return self._json(
                201,
                app.submit_attempt(
                    session_id=parts[1],
                    concept_id=body.get("concept_id", ""),
                    question_id=body.get("question_id", ""),
                    answer_markdown=body.get("answer_markdown", ""),
                    idempotency_key=body.get("idempotency_key", ""),
                ),
            )
        if method == "POST" and len(parts) == 3 and parts[0] == "sessions" and parts[2] == "tutor-stream":
            return self._stream_tutor(app, parts[1], body)
        if method == "POST" and parts == ["concept-chats"]:
            return self._json(
                201,
                app.create_concept_chat(
                    deck_id=body.get("deck_id") or None,
                    idempotency_key=body.get("idempotency_key", ""),
                ),
            )
        if method == "GET" and parts == ["concept-chats", "current"]:
            return self._json(200, app.get_current_concept_chat())
        if method == "GET" and parts == ["concept-chats"]:
            return self._json(200, app.list_concept_chats())
        if method == "GET" and len(parts) == 2 and parts[0] == "concept-chats":
            return self._json(200, app.get_concept_chat(parts[1]))
        if method == "POST" and parts == ["concept-chats", "current", "messages"]:
            return self._stream_concept_chat(app, None, body)
        if method == "POST" and len(parts) == 3 and parts[0] == "concept-chats" and parts[2] == "messages":
            return self._stream_concept_chat(app, parts[1], body)
        if method == "POST" and len(parts) == 3 and parts[0] == "concept-chats" and parts[2] == "draft-concept":
            return self._json(200, app.draft_concept_from_chat(parts[1], current_draft=body.get("current_draft") or None))
        if method == "POST" and len(parts) == 3 and parts[0] == "concept-chats" and parts[2] == "conclude":
            return self._json(
                200,
                app.conclude_concept_chat(
                    reason=body.get("reason", ""),
                    concept_id=body.get("concept_id") or None,
                    idempotency_key=body.get("idempotency_key", ""),
                    expected_chat_id=parts[1],
                ),
            )
        if method == "POST" and len(parts) == 3 and parts[0] == "sessions" and parts[2] == "finish":
            return self._json(200, app.finish_session(session_id=parts[1], idempotency_key=body.get("idempotency_key", "")))
        if method == "POST" and len(parts) == 3 and parts[0] == "sessions" and parts[2] == "finish-presentation":
            return self._json(
                200,
                app.finish_presentation(
                    session_id=parts[1],
                    presentation_id=body.get("presentation_id", ""),
                    idempotency_key=body.get("idempotency_key", ""),
                ),
            )
        if method == "GET" and len(parts) == 2 and parts[0] == "generation-batches":
            return self._json(200, app.get_generation_batch(parts[1]))
        if method == "GET" and parts == ["sync-status"]:
            return self._json(200, app.sync_status())
        if method == "GET" and len(parts) == 2 and parts[0] == "assets":
            return self._serve_asset(app, parts[1])
        if method == "POST" and parts == ["roam-nodes", "sync"]:
            return self._json(
                200,
                app.sync_roam_nodes(nodes=body.get("nodes") or [], idempotency_key=body.get("idempotency_key", "")),
            )
        if method == "GET" and parts == ["roam-nodes"]:
            return self._json(200, app.list_unconverted_roam_nodes())
        if method == "POST" and len(parts) == 3 and parts[0] == "roam-nodes" and parts[2] == "assign-deck":
            return self._json(
                200,
                app.create_concept_from_roam_node(
                    node_id=parts[1],
                    deck_id=body.get("deck_id", ""),
                    idempotency_key=body.get("idempotency_key", ""),
                ),
            )
        if method == "GET" and len(parts) == 2 and parts[0] == "roam-nodes":
            return self._json(200, app.get_roam_node(parts[1]))
        if method == "GET" and len(parts) == 3 and parts[0] == "roam-nodes" and parts[2] == "graph":
            radius = int(parse_qs(urlparse(self.path).query).get("radius", ["1"])[0])
            return self._json(200, app.get_roam_node_graph(parts[1], radius=radius))
        self._json(404, {"error": "Not found"})

    # Serves a previously uploaded, content-addressed asset (e.g. a chat-attached image or PDF) straight
    # from the learning repo. Content-addressed by sha256, so it's safe to cache indefinitely --
    # the same URL can never later point at different bytes.
    def _serve_asset(self, app: TrainerApp, filename: str):
        try:
            data = app.git_writer.read_asset(f"assets/{filename}")
        except (FileNotFoundError, LearningRepoError):
            return self._json(404, {"error": "Not found"})
        content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        self.send_response(200)
        self._last_status = 200
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        self.end_headers()
        self.wfile.write(data)

    # Checks HTTP Basic Auth credentials against TRAINER_AUTH_USERNAME/PASSWORD. Auth is skipped
    # entirely (returns True) when neither is configured, preserving frictionless local dev/tests;
    # a deployed instance sets both to gate the whole app (static assets included), since this
    # single-user tool has no other access control. Read per request (not cached) so tests can
    # toggle it; the .env file itself is loaded once, in main().
    def _authenticated(self) -> bool:
        username = os.environ.get("TRAINER_AUTH_USERNAME")
        password = os.environ.get("TRAINER_AUTH_PASSWORD")
        if not username and not password:
            return True
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        try:
            decoded = base64.b64decode(header[len("Basic "):]).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return False
        supplied_username, _, supplied_password = decoded.partition(":")
        return hmac.compare_digest(supplied_username, username or "") and hmac.compare_digest(
            supplied_password, password or ""
        )

    # Drains any request body before responding so a rejected request doesn't leave unread bytes
    # on a keep-alive connection, then prompts the browser's native Basic Auth login dialog.
    def _unauthorized(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length:
            self.rfile.read(length)
        data = json.dumps({"error": "Unauthorized"}, sort_keys=True).encode("utf-8")
        self.send_response(401)
        self._last_status = 401
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("WWW-Authenticate", 'Basic realm="AI Trainer"')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _log_error(self, method: str, path: str, status: int, exc: Exception) -> None:
        print(f"ERROR {method} {path} -> {status}: {exc}", flush=True)
        get_runtime_logger().error("api.request.failed", exc, method=method, path=path, status=status)

    def _stream_tutor(self, app: TrainerApp, session_id: str, body: dict):
        events = app.tutor_stream(
            session_id=session_id,
            message=body.get("message", ""),
            idempotency_key=body.get("idempotency_key", ""),
            presentation_id=body.get("presentation_id") or None,
            attachments=body.get("attachments") or None,
        )
        self._stream_events(events, "api.tutor_stream.disconnected", session_id=session_id)

    def _stream_concept_chat(self, app: TrainerApp, chat_id: Optional[str], body: dict):
        events = app.concept_chat_stream(
            chat_id=chat_id,
            message=body.get("message", ""),
            idempotency_key=body.get("idempotency_key", ""),
            attachments=body.get("attachments") or None,
            current_draft=body.get("current_draft") or None,
        )
        self._stream_events(events, "api.concept_chat_stream.disconnected", chat_id=chat_id)

    def _stream_events(self, events, disconnect_log_event: str, **log_fields):
        self.send_response(200)
        self._last_status = 200
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            for event in events:
                payload = json.dumps(event, sort_keys=True)
                self.wfile.write(f"event: {event['type']}\n".encode("utf-8"))
                self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            get_runtime_logger().info(disconnect_log_event, **log_fields)

    # A chat message can now carry several base64-encoded attachments (images or PDFs), which can
    # make a JSON body much larger than any prior request shape here ever was. Capped well above a
    # realistic worst case (6 attachments x 15MB, see MAX_ATTACHMENT_BYTES in the frontend's
    # attachment.ts, plus base64's ~33% expansion and JSON overhead) so a misbehaving client can't
    # force the whole request into memory unbounded -- worth keeping an eye on given the deployed
    # instance's limited RAM, but a single legitimate attached paper won't come
    # close to this ceiling.
    MAX_BODY_BYTES = 150 * 1024 * 1024

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length == 0:
            return {}
        if length > self.MAX_BODY_BYTES:
            self.rfile.read(length)
            raise AppError("Request body too large")
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise AppError("Request body must be valid JSON") from exc
        if not isinstance(body, dict):
            raise AppError("Request body must be a JSON object")
        return body

    def _json(self, status: int, payload: dict):
        data = json.dumps(payload, sort_keys=True).encode("utf-8")
        self.send_response(status)
        self._last_status = status
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; connect-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; font-src 'self'; script-src 'self'")
        self.end_headers()
        self.wfile.write(data)

    def _static(self, request_path: str):
        # The frontend is a Vite/React app now: only apps/web/dist (the build output) is directly
        # servable static content -- apps/web itself is TSX/JSX source, not browser-runnable HTML/JS.
        web_root = Path(os.environ.get("TRAINER_WEB_ROOT", "apps/web/dist")).resolve()
        rel = "index.html" if request_path in {"", "/"} else request_path.lstrip("/")
        posix = PurePosixPath(rel)
        if posix.is_absolute() or ".." in posix.parts:
            return self._json(404, {"error": "Not found"})
        path = web_root / Path(*posix.parts)
        if not path.exists() or not path.is_file():
            path = web_root / "index.html"
        data = path.read_bytes()
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_response(200)
        self._last_status = 200
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; connect-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; font-src 'self'; script-src 'self'")
        self.end_headers()
        self.wfile.write(data)


def main():
    load_local_env()
    # The app itself is built on the first request; check the model settings now so a missing API
    # key stops startup with a clear message instead of failing that request.
    model_gateway_from_env()
    port = int(os.environ.get("TRAINER_PORT", "8000"))
    host = os.environ.get("TRAINER_HOST", "127.0.0.1")
    server = ThreadingHTTPServer((host, port), TrainerRequestHandler)
    print(f"zettelkasten-trainer listening on http://{host}:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
