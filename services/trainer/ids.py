import uuid
from threading import Lock

try:
    from uuid import uuid7 as _stdlib_uuid7
except ImportError:
    _stdlib_uuid7 = None

try:
    import uuid6
except ImportError:
    uuid6 = None


_id_lock = Lock()


def new_id() -> str:
    """Return an RFC 9562 UUIDv7 domain ID."""
    with _id_lock:
        if _stdlib_uuid7:
            return str(_stdlib_uuid7())
        if uuid6:
            return str(uuid6.uuid7())
    raise RuntimeError("UUIDv7 generation requires Python 3.14+ or the pinned uuid6 package")


def parse_id(value: str) -> uuid.UUID:
    """Parse a domain ID into a UUID object for validation and tests."""
    return uuid.UUID(value)
