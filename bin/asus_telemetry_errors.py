"""Minimal error envelopes through the established Sentry SDK, without PII."""

import importlib
import logging
import re
import traceback

from asus_telemetry_transport import ErrorTransport

_LOG = logging.getLogger(__name__)


def safe_symbol(value):
    """Only source identifiers are eligible for outbound diagnostic metadata."""
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.<>]{0,119}", value) else "unknown"


def safe_frames(error):
    """Retain source locations, never absolute paths, locals or source snippets."""
    return [safe_frame(frame.filename, frame.name, frame.lineno) for frame in traceback.extract_tb(error.__traceback__)[-30:]]


def safe_frame(filename, function, lineno):
    """Keep a source basename and identifier without disclosing its directory."""
    basename = filename.rsplit("/", 1)[-1]
    if not re.fullmatch(r"asus_[a-z_]+\.py", basename):
        basename = "external.py"
    return {"filename": basename, "function": safe_symbol(function), "lineno": lineno}


def scrub_event(event, _hint):
    """Use an allowlist even for SDK-added host context and future integrations."""
    allowed = {
        "event_id",
        "timestamp",
        "platform",
        "level",
        "release",
        "environment",
        "message",
        "exception",
        "tags",
        "fingerprint",
        "stacktrace",
    }
    return {key: value for key, value in event.items() if key in allowed}


def create_client(settings):
    """Keep the SDK isolated from global integrations to avoid duplicate reports."""
    if not settings.dsn:
        return None
    try:
        sdk = importlib.import_module("sentry_sdk")
        return sdk.Client(
            dsn=settings.dsn,
            default_integrations=False,
            auto_enabling_integrations=False,
            before_send=scrub_event,
            release=settings.release,
            environment=settings.environment,
            server_name="asus-zenbook-linux-tools",
            shutdown_timeout=2,
            transport_queue_size=64,
        )
    except ImportError:
        return fallback_client(settings)
    except (ValueError, TypeError, RuntimeError, OSError):
        _LOG.error("Better Stack Errors unavailable: install a supported sentry-sdk and check configuration")
        return None


def fallback_client(settings):
    """Keep default error reporting available without an optional distro SDK."""
    try:
        return ErrorTransport(settings)
    except (RuntimeError, OSError):
        _LOG.error("Better Stack Errors unavailable: background worker could not start")
        return None


def error_tags(settings, stage):
    """Fixed names plus the random installation ID, when one is kept."""
    tags = {"component": settings.component, "stage": stage}
    if settings.installation_id:
        tags["installation_id"] = settings.installation_id
    return tags


def error_event(settings, stage, error=None, location=None):
    """Preserve exception class and numeric errno without arbitrary error text."""
    event = {
        "level": "error",
        "message": stage,
        "release": settings.release,
        "environment": settings.environment,
        "tags": error_tags(settings, stage),
    }
    if location is not None:
        event["stacktrace"] = {"frames": [safe_frame(location.pathname, location.funcName, location.lineno)]}
    if error is not None:
        kind = safe_symbol(type(error).__name__)
        event["exception"] = {
            "values": [
                {
                    "type": kind,
                    "value": kind,
                    "stacktrace": {"frames": safe_frames(error)},
                }
            ]
        }
        if isinstance(error, OSError) and isinstance(error.errno, int):
            event["tags"]["errno"] = str(error.errno)
    return event
