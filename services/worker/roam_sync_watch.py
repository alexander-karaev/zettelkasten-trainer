"""Watches a local org-roam folder and pushes changed/new .org files to the deployed trainer server.

Does no org parsing itself -- it just reads bytes and POSTs them to /api/roam-nodes/sync, which
does all `:ID:`/title/link extraction server-side (the same endpoint the browser's "Choose Folder"
import also calls). Polling rather than a filesystem-events library (e.g. watchdog) to avoid adding
a new dependency for what only needs to notice changes within a human's edit-save cycle, not
sub-second responsiveness.

Usage:
    python services/worker/roam_sync_watch.py --folder ~/org/roam --server-url https://host \
        --username trainer --password '...' [--interval 30] [--ca-cert path/to/ca.pem]

Credentials can also come from TRAINER_AUTH_USERNAME / TRAINER_AUTH_PASSWORD / TRAINER_SERVER_URL
env vars instead of flags, so a real password need not appear in shell history.
"""
import argparse
import base64
import hashlib
import json
import os
import ssl
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict


def find_org_files(folder: Path) -> Dict[str, Path]:
    # Emacs leaves a ".#<filename>" lock file next to any open buffer -- a symlink that's often
    # dangling (points at a session/user string, not a real file) once the editor closes it, which
    # crashes a plain read_text(). Skip both that naming convention and any other path that isn't
    # actually a readable file (e.g. a broken symlink under some other name).
    return {
        str(path.relative_to(folder)): path
        for path in folder.rglob("*.org")
        if not path.name.startswith(".#") and path.is_file()
    }


def sync_batch(server_url: str, username: str, password: str, nodes: list, ssl_context) -> None:
    body = json.dumps({"nodes": nodes, "idempotency_key": f"roam-sync-watch-{time.time_ns()}"}).encode("utf-8")
    request = urllib.request.Request(
        server_url.rstrip("/") + "/api/roam-nodes/sync",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    if username or password:
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        request.add_header("Authorization", f"Basic {token}")
    with urllib.request.urlopen(request, context=ssl_context, timeout=30) as response:
        result = json.loads(response.read().decode("utf-8"))
    if result["indexed_node_ids"]:
        print(f"synced {len(result['indexed_node_ids'])} node(s): {', '.join(result['indexed_node_ids'])}", flush=True)
    if result["affected_concept_ids"]:
        print(f"re-queued {len(result['affected_concept_ids'])} affected concept(s) for regeneration", flush=True)


def watch(folder: Path, server_url: str, username: str, password: str, interval: int, ca_cert: str = None) -> None:
    ssl_context = ssl.create_default_context(cafile=ca_cert) if ca_cert else None
    last_hash: Dict[str, str] = {}
    print(f"Watching {folder} every {interval}s -> {server_url}", flush=True)
    while True:
        batch = []
        for rel_path, path in find_org_files(folder).items():
            content = path.read_text(encoding="utf-8")
            digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
            if last_hash.get(rel_path) == digest:
                continue
            last_hash[rel_path] = digest
            batch.append({"path": rel_path, "content": content})
        if batch:
            try:
                sync_batch(server_url, username, password, batch, ssl_context)
            except (urllib.error.URLError, OSError) as exc:
                print(f"WARNING sync failed, will retry next cycle: {exc}", flush=True)
        time.sleep(interval)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", required=True, type=Path, help="Local org-roam folder to watch")
    parser.add_argument("--server-url", default=os.environ.get("TRAINER_SERVER_URL"), help="e.g. https://host")
    parser.add_argument("--username", default=os.environ.get("TRAINER_AUTH_USERNAME", ""))
    parser.add_argument("--password", default=os.environ.get("TRAINER_AUTH_PASSWORD", ""))
    parser.add_argument("--interval", type=int, default=30, help="Poll interval in seconds")
    parser.add_argument("--ca-cert", default=None, help="Path to a private CA cert, if the server uses one")
    args = parser.parse_args()
    if not args.server_url:
        parser.error("--server-url is required (or set TRAINER_SERVER_URL)")
    watch(args.folder.expanduser(), args.server_url, args.username, args.password, args.interval, args.ca_cert)


if __name__ == "__main__":
    main()
