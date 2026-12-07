"""The app's single notion of "now", so tests can freeze time in one place:

    with patch("services.trainer.app.clock.now", return_value="2026-01-01T00:00:00Z"): ...
"""

from ..timeutils import utc_now_iso


def now() -> str:
    return utc_now_iso()
