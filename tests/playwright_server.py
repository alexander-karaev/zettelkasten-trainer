"""Disposable real API server used only by the Playwright test fixture."""
import os
import time
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from services.api import server
from services.trainer.application import TrainerApp
from services.trainer.local_gateway import DeterministicModelGateway


class ScenarioGateway(DeterministicModelGateway):
    # A test makes grading fail, as a malformed model reply would, by creating this file next to
    # the database -- and lets it succeed again by deleting it.
    def generate_structured(self, *, role, **kwargs):
        flag = Path(os.environ.get("TRAINER_DB_PATH", "")).parent / "fail-evaluator"
        if role == "evaluator" and flag.exists():
            raise RuntimeError("Anthropic evaluator response omitted required field(s) after 3 attempts: user_feedback_markdown")
        # And "hold-evaluator" holds grading until it's deleted, so a test can see what the app
        # shows while grading is still under way.
        while role == "evaluator" and (flag.parent / "hold-evaluator").exists():
            time.sleep(0.1)
        result = super().generate_structured(role=role, **kwargs)
        # Likewise "ungraded-evaluator": every chat is judged too thin to grade.
        if role == "evaluator" and (flag.parent / "ungraded-evaluator").exists():
            result.pop("scheduling_signal", None)
            result = {**result, "verdict": "ungraded", "ungraded_reason": "Too thin to judge."}
        return result

    def stream_text(self, **kwargs):
        for event in super().stream_text(**kwargs):
            time.sleep(float(os.environ.get("PLAYWRIGHT_TUTOR_CHUNK_DELAY", "0")))
            yield event


if __name__ == "__main__":
    server.APP = TrainerApp(gateway=ScenarioGateway())
    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.TrainerRequestHandler)
    print(f"PLAYWRIGHT_URL=http://127.0.0.1:{httpd.server_port}", flush=True)
    httpd.serve_forever()
