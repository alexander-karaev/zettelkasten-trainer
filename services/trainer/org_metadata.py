import hashlib
import re
from typing import List, Optional

# A node's id lives in a `:PROPERTIES: ... :ID: <uuid> ... :END:` drawer, almost always right at the
# top of the file for a file-level org-roam node (the common one-note-per-file convention this
# import path assumes, matching how "Choose Folder" already treats one file as one concept).
_ID_PATTERN = re.compile(r"^[\t ]*:ID:[\t ]+(\S+)[\t ]*$", re.MULTILINE | re.IGNORECASE)

# Mirrors apps/web/src/lib/conceptImport.ts's title-extraction regex exactly, so a file gets the
# same title whether it's read client-side for a concept or indexed server-side as a roam node.
_TITLE_PATTERN = re.compile(r"^[\t ]*#\+title:[\t ]*(.*)$", re.MULTILINE | re.IGNORECASE)

# org-roam id-links: [[id:UUID]] or [[id:UUID][description]].
_LINK_PATTERN = re.compile(r"\[\[id:([^\]]+)\]")


def extract_node_id(text: str) -> Optional[str]:
    match = _ID_PATTERN.search(text)
    return match.group(1) if match else None


def extract_title(text: str, fallback: str) -> str:
    match = _TITLE_PATTERN.search(text)
    title = match.group(1).strip() if match else ""
    return title or fallback


def extract_outgoing_links(text: str) -> List[str]:
    # A node id may appear in more than one link; callers want the distinct set of targets.
    seen = []
    for match in _LINK_PATTERN.finditer(text):
        node_id = match.group(1)
        if node_id not in seen:
            seen.append(node_id)
    return seen


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
