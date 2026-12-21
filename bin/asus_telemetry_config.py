"""Explicit opt-in telemetry configuration; never embed ingestion credentials."""

import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Settings:
    """Independent destinations for error tracking and structured analytics."""

    component: str
    release: str
    endpoint: str = ""
    token: str = ""
    dsn: str = ""


def release_version():
    """Read the canonical version from checkout or native package payload."""
    candidates = (
        Path(__file__).resolve().parent / "asus-zenbook-version",
        Path(__file__).resolve().parent.parent / "VERSION",
        Path("/usr/share/asus-zenbook-linux-tools/VERSION"),
    )
    for path in candidates:
        try:
            value = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if re.fullmatch(r"\d+\.\d+\.\d+", value):
            return value
    return "unknown"


def destination_authority(parsed):
    """Reject non-HTTPS authorities and embedded password or port syntax."""
    host = parsed.hostname or ""
    if parsed.scheme != "https" or not re.fullmatch(r"s\d+\.[a-z0-9-]+\.betterstackdata\.com", host):
        return False
    return not any((parsed.query, parsed.fragment, parsed.password, ":" in parsed.netloc.rsplit("@", 1)[-1]))


def valid_destination(value, *, errors=False):
    """Allow only HTTPS ingestion hosts, excluding redirects and custom ports."""
    parsed = urlsplit(value)
    if not destination_authority(parsed):
        return False
    if errors:
        return valid_error_path(parsed)
    return parsed.netloc == parsed.hostname and parsed.path in ("", "/")


def valid_error_path(parsed):
    """An Errors DSN needs a public ingest key and numeric application ID."""
    return bool(re.fullmatch(r"[A-Za-z0-9]+", parsed.username or "") and re.fullmatch(r"/\d+", parsed.path))


def valid_token(token):
    """Prevent malformed header values without logging the rejected token."""
    return not token or bool(re.fullmatch(r"[A-Za-z0-9_-]{1,256}", token))


def validate_logs(endpoint, token):
    """Check independent Logs credentials without echoing their contents."""
    if endpoint and not valid_destination(endpoint):
        raise ValueError("Invalid Better Stack Logs endpoint")
    if bool(endpoint) != bool(token):
        raise ValueError("Logs requires both endpoint and token")
    if not valid_token(token):
        raise ValueError("Invalid Better Stack Logs token")


def load_settings(component):
    """Return no configuration unless an operator explicitly enables telemetry."""
    if os.environ.get("ASUS_TELEMETRY_ENABLED") != "1":
        return None
    if component not in {"hotkey", "touchpad", "verification"}:
        raise ValueError("Unknown telemetry component")
    endpoint = os.environ.get("ASUS_BETTER_STACK_ENDPOINT", "")
    token = os.environ.get("ASUS_BETTER_STACK_TOKEN", "")
    dsn = os.environ.get("ASUS_BETTER_STACK_DSN", "")
    validate_logs(endpoint, token)
    if dsn and not valid_destination(dsn, errors=True):
        raise ValueError("Invalid Better Stack Errors DSN")
    return Settings(component, release_version(), endpoint, token, dsn)
