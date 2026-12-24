"""Random installation ID: groups reports without identifying the computer."""

import contextlib
import os
import re
import uuid
from pathlib import Path

STATE_DIR = "/var/lib/asus-zenbook-linux-tools"
FILE_NAME = "installation-id"


def installation_id():
    """Return this installation's random ID, or "" when it cannot be kept.

    The ID is a random UUID, never derived from hardware, host or user names.
    """
    path = Path(os.environ.get("ASUS_TELEMETRY_STATE_DIR") or STATE_DIR) / FILE_NAME
    return _read(path) or _create(path)


def _read(path):
    try:
        value = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return ""
    return value if re.fullmatch(r"[0-9a-f]{32}", value) else ""


def _create(path):
    """Publish a complete file with link(), so daemons starting together agree."""
    temporary = path.with_name(f".{FILE_NAME}-{uuid.uuid4().hex}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(uuid.uuid4().hex + "\n", encoding="ascii")
        _publish(temporary, path)
    except OSError:
        return ""
    finally:
        _discard(temporary)
    return _read(path)


def _publish(temporary, path):
    try:
        os.link(temporary, path)
    except FileExistsError:
        # Another daemon won, or the old file is damaged and must be replaced.
        if not _read(path):
            os.replace(temporary, path)


def _discard(path):
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)
