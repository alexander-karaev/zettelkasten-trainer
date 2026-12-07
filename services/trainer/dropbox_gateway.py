import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional, Protocol, runtime_checkable


class DropboxError(RuntimeError):
    pass


@runtime_checkable
class DropboxGateway(Protocol):
    # False means no app is registered at all -- promote/edit must not attempt a sync or queue a
    # retry, matching this app's existing principle that the org-roam layer is strictly opt-in.
    # True does not mean every call succeeds, just that it's worth trying.
    configured: bool

    def upload(self, path: str, content: str) -> None:
        """Write content to path in the user's real Dropbox (mode: overwrite). Raises DropboxError
        on any failure; never returns partial success."""
        ...


class NullDropboxGateway:
    """The default when no Dropbox app is configured at all."""

    configured = False

    def upload(self, path: str, content: str) -> None:
        raise DropboxError("Dropbox is not configured")


class DropboxApiGateway:
    """Writes directly to the real Dropbox folder via the HTTP API -- no daemon,
    no sync client running anywhere, just one upload call per promote/edit. Full Dropbox access,
    not App Folder, authenticated via a long-lived refresh token exchanged
    for short-lived access tokens on demand, same model rclone/any OAuth Dropbox app uses.
    """

    configured = True

    def __init__(
        self,
        *,
        refresh_token: str,
        client_id: str,
        client_secret: str,
        timeout: float = 15.0,
    ):
        self._refresh_token = refresh_token
        self._client_id = client_id
        self._client_secret = client_secret
        self._timeout = timeout
        self._access_token: Optional[str] = None
        self._access_token_expires_at: float = 0.0

    def upload(self, path: str, content: str) -> None:
        token = self._access_token_for_call()
        request = urllib.request.Request(
            "https://content.dropboxapi.com/2/files/upload",
            data=content.encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {token}",
                "Dropbox-API-Arg": json.dumps({"path": path, "mode": "overwrite", "mute": True}),
                "Content-Type": "application/octet-stream",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                response.read()
        except (urllib.error.URLError, OSError) as exc:
            raise DropboxError(f"Dropbox upload to {path} failed: {exc}") from exc

    def probe(self) -> None:
        """Run only while Dropbox has an open problem: a fresh token refresh (so a
        revoked grant fails here rather than hiding behind a cached token) plus one authenticated
        call. Raises DropboxError on failure."""
        self._access_token = None
        request = urllib.request.Request(
            "https://api.dropboxapi.com/2/users/get_current_account",
            data=b"null",
            method="POST",
            headers={"Authorization": f"Bearer {self._access_token_for_call()}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                response.read()
        except (urllib.error.URLError, OSError) as exc:
            raise DropboxError(f"Dropbox account check failed: {exc}") from exc

    # Refreshes a bit before the real expiry (60s margin) rather than racing it; cached in memory
    # only -- a process restart just means the next call refreshes again, harmless either way.
    def _access_token_for_call(self) -> str:
        if self._access_token and time.monotonic() < self._access_token_expires_at:
            return self._access_token
        body = urllib.parse.urlencode(
            {
                "grant_type": "refresh_token",
                "refresh_token": self._refresh_token,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            "https://api.dropboxapi.com/oauth2/token",
            data=body,
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, OSError) as exc:
            raise DropboxError(f"Dropbox token refresh failed: {exc}") from exc
        self._access_token = payload["access_token"]
        self._access_token_expires_at = time.monotonic() + payload.get("expires_in", 14400) - 60
        return self._access_token


def build_org_roam_file(node_id: str, title: str, markdown: str) -> str:
    """Builds the org-roam file content for a direct Dropbox write. Uses node_id as the filename
    (see dropbox_path), not org-roam's own <timestamp>-<slug>.org convention -- org-roam identifies
    notes by :ID:, not filename, so nothing about how this looks or links in Emacs changes."""
    return "\n".join([":PROPERTIES:", f":ID:       {node_id}", ":END:", f"#+title: {title}", "", markdown, ""])


def dropbox_path(roam_folder: str, node_id: str) -> str:
    folder = roam_folder.rstrip("/")
    return f"{folder}/{node_id}.org"
