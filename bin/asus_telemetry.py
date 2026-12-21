"""Opt-in failure diagnostics and coarse outcomes, isolated from input events."""

import functools
import logging
import math
import os
import threading
import time
from collections import deque

from asus_telemetry_config import load_settings
from asus_telemetry_errors import create_client, error_event
from asus_telemetry_transport import LogTransport

_LOG = logging.getLogger(__name__)
_STATE = {"active": None}
_FEATURES = {"screenshot", "screenpad-toggle", "screenpad-brightness", "fan-toggle", "camera-toggle", "display-mode", "control-center"}
_EVENTS = {"app.started", "app.stopped", "helper.completed", "runtime.warning", "daemon.failed", "thread.failed", "verification.failed"}
_ERRORS = {"runtime.warning", "daemon.failed", "thread.failed", "verification.failed"}
_OUTCOMES = {"success", "failed", "timeout", "unavailable", "cancelled"}


class Telemetry(logging.Handler):
    """One lifecycle-owned reporter with bounded network and repetition budgets."""

    def __init__(self, settings):
        super().__init__(level=logging.WARNING)
        self.settings = settings
        self.logs = LogTransport(settings) if settings.endpoint else None
        self.errors = create_client(settings)
        self.seen = deque(maxlen=64)
        self.budget = {}
        self.lifecycle = {"finished": False, "window": time.monotonic()}
        self.guard = threading.Lock()

    def allowed(self, key):
        """At most 60 events/minute and three repeats per error stage/class."""
        with self.guard:
            if time.monotonic() - self.lifecycle["window"] >= 60:
                self.lifecycle["window"] = time.monotonic()
                self.budget.clear()
            if sum(self.budget.values()) >= 60:
                return False
            count = self.budget.get(key, 0)
            if key.startswith("error:") and count >= 3:
                return False
            self.budget[key] = count + 1
            return True

    def event(self, name, **fields):
        """Send only catalogued, numeric or enumerated analytics fields."""
        if name not in _EVENTS or not self.logs:
            return False
        if not self.allowed(name):
            return False
        event = {
            "dt": time.time(),
            "message": name,
            "event": name,
            "component": self.settings.component,
            "release": self.settings.release,
            "schema_version": 1,
        }
        event.update(safe_fields(fields))
        return self.logs.submit(event)

    def failure(self, stage, error=None, location=None):
        """Report original exceptions once; repeated failure classes are capped."""
        if stage not in _ERRORS or not self.errors:
            return
        if self.duplicate(error):
            return
        kind = type(error).__name__
        if self.allowed(f"error:{stage}:{kind}"):
            self.errors.capture_event(error_event(self.settings, stage, error, location))

    def duplicate(self, error):
        """Keep a bounded set of exception identities to coalesce log-and-raise."""
        if error is None:
            return False
        with self.guard:
            if any(item is error for item in self.seen):
                return True
            self.seen.append(error)
        return False

    def emit(self, record):
        """Only product warnings; never forward formatted text or logger arguments."""
        if not record.name.startswith("asus_") or record.name.startswith("asus_telemetry"):
            return
        error = record.exc_info[1] if record.exc_info else None
        self.failure("runtime.warning", error, record)
        self.event("runtime.warning", outcome="failed")

    def close(self):
        """Flush each independent destination with a bounded shutdown wait."""
        if self.lifecycle["finished"]:
            return
        self.lifecycle["finished"] = True
        if self.logs:
            self.logs.close()
        if self.errors:
            self.errors.close(timeout=2)
        super().close()


def safe_fields(fields):
    """Reject arbitrary tags, input data, non-finite numbers and strings."""
    result = {}
    for key, choices in (("feature", _FEATURES), ("outcome", _OUTCOMES)):
        value = fields.get(key)
        if isinstance(value, str) and value in choices:
            result[key] = value
    duration = fields.get("duration_ms")
    if valid_duration(duration):
        result["duration_ms"] = min(duration, 3600000)
    return result


def valid_duration(duration):
    """Accept only finite nonnegative durations, excluding boolean values."""
    return type(duration) in (int, float) and math.isfinite(duration) and duration >= 0


def report_helper(path, outcome, started):
    """Report completion, never dispatch as success or any command arguments."""
    reporter = _STATE["active"]
    if reporter is None:
        return
    feature = os.path.basename(path).removeprefix("asus-").removesuffix(".sh")
    reporter.event("helper.completed", feature=feature, outcome=outcome, duration_ms=(time.monotonic() - started) * 1000)
    if outcome != "success":
        reporter.failure("runtime.warning")


def start(component):
    """Invalid opt-in configuration is visible locally but cannot break hardware."""
    try:
        settings = load_settings(component)
        return Telemetry(settings) if settings else None
    except (ValueError, RuntimeError, OSError):
        _LOG.error("Telemetry could not start; check Better Stack configuration")
        return None


def observed_daemon(component):
    """Wrap daemon lifetime without altering exit codes or original exceptions."""

    def decorate(function):
        @functools.wraps(function)
        def wrapped(*args, **kwargs):
            reporter = start(component)
            if reporter is None:
                return function(*args, **kwargs)
            return run_observed(reporter, function, args, kwargs)

        return wrapped

    return decorate


def run_observed(reporter, function, args, kwargs):
    """Install and restore logging/thread hooks for one daemon invocation."""
    previous = _STATE["active"]
    old_hook = threading.excepthook
    _STATE["active"] = reporter
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger().addHandler(reporter)

    def thread_failed(arguments):
        reporter.failure("thread.failed", arguments.exc_value)
        old_hook(arguments)

    threading.excepthook = thread_failed
    reporter.event("app.started")
    try:
        return function(*args, **kwargs)
    except (Exception, SystemExit) as error:
        if not isinstance(error, SystemExit) or error.code not in (0, None):
            reporter.failure("daemon.failed", error)
        raise
    finally:
        reporter.event("app.stopped")
        threading.excepthook = old_hook
        logging.getLogger().removeHandler(reporter)
        _STATE["active"] = previous
        reporter.close()
