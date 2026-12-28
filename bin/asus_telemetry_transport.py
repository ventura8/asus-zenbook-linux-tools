"""Bounded background delivery to Better Stack's HTTPS Logs API."""

import http.client
import json
import logging
import queue
import threading
import time
import uuid
from urllib.parse import urlsplit

_LOG = logging.getLogger(__name__)

OFFLINE = 0
SERVER_DELAYS = (0.25, 0.5)
# Daemons start before the network does, and Wi-Fi can take minutes to connect.
OFFLINE_DELAYS = (0.25, 0.5, 5, 10, 20, 30, 60, 60, 60, 60)


def create_transport(settings):
    """An unavailable worker disables Logs independently from error reporting."""
    if not settings.logs_enabled or not (settings.endpoint or settings.dsn):
        return None
    try:
        return LogTransport(settings)
    except (RuntimeError, OSError):
        _LOG.error("Better Stack Logs unavailable: background worker could not start")
        return None


def encode_json(value):
    """Use UTF-8 bytes for exact envelope lengths and reject non-finite numbers."""
    return json.dumps(value, separators=(",", ":"), allow_nan=False).encode()


def log_envelope(settings, event):
    """Send analytics as structured logs, never as error issues."""
    types = {str: "string", int: "integer", float: "double"}
    attributes = {key: {"type": types[type(value)], "value": value} for key, value in event.items() if key not in {"dt", "message"}}
    payload = encode_json(
        {
            "items": [
                {
                    "timestamp": event["dt"],
                    "trace_id": uuid.uuid4().hex,
                    "level": "info",
                    "body": event["message"],
                    "attributes": attributes,
                }
            ]
        }
    )
    header = {"type": "log", "item_count": 1, "content_type": "application/vnd.sentry.items.log+json", "length": len(payload)}
    return envelope(settings.dsn, payload, header)


def envelope(dsn, payload, header, event_id=None):
    """Frame one item without adding host, user or SDK context."""
    return b"\n".join((encode_json({"event_id": event_id or uuid.uuid4().hex, "dsn": dsn}), encode_json(header), payload, b""))


def envelope_request(dsn, body):
    """Use only the public key for the application's Sentry-compatible endpoint."""
    parsed = urlsplit(dsn)
    return (
        parsed.hostname,
        f"/api{parsed.path}/envelope/",
        body,
        {
            "Content-Type": "application/x-sentry-envelope",
            "X-Sentry-Auth": f"Sentry sentry_version=7, sentry_key={parsed.username}",
        },
    )


def log_request(settings, event):
    """Prefer an explicit private Logs destination; otherwise use the public DSN."""
    if settings.endpoint:
        return (
            urlsplit(settings.endpoint).hostname,
            "/",
            encode_json(event),
            {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {settings.token}",
            },
        )
    return envelope_request(settings.dsn, log_envelope(settings, event))


class LogTransport:
    """Drop overload instead of blocking hardware input or accumulating on disk."""

    def __init__(self, settings):
        self.settings = settings
        self.pending = queue.Queue(maxsize=128)
        self.stopping = threading.Event()
        self.dropped = 0
        self.delivered = 0
        self.failed = 0
        self.worker = threading.Thread(target=self.run, name="asus-telemetry", daemon=True)
        self.worker.start()

    def submit(self, event):
        """Enqueue without waiting; report overload through local counters."""
        if self.stopping.is_set():
            return False
        try:
            self.pending.put_nowait(event)
        except queue.Full:
            self.dropped += 1
            return False
        return True

    def post(self, event):
        """Use a fixed two-second timeout and never follow HTTP redirects."""
        host, path, body, headers = self.request(event)
        connection = http.client.HTTPSConnection(host, timeout=2)
        try:
            if not self.connect(connection):
                return OFFLINE
            connection.request("POST", path, body, headers)
            return connection.getresponse().status
        finally:
            connection.close()

    @staticmethod
    def connect(connection):
        """Tell "no network yet" apart from a server that failed to answer."""
        try:
            connection.connect()
        except OSError:
            return False
        return True

    def request(self, event):
        """Build the selected analytics protocol without changing worker behavior."""
        return log_request(self.settings, event)

    def deliver(self, event):
        """Retry transient failures a bounded number of times, with interruptible backoff."""
        failures = {True: 0, False: 0}
        while True:
            status = self.attempt(event)
            if status in (200, 202):
                self.delivered += 1
                return
            offline = status == OFFLINE
            if not self.retry(status, failures[offline]):
                break
            failures[offline] += 1
        self.failed += 1
        if self.failed == 1:
            _LOG.warning("Better Stack delivery failed; see telemetry counters")

    def attempt(self, event):
        """Map network failures onto the same bounded server-error retry policy."""
        try:
            return self.post(event)
        except (OSError, http.client.HTTPException):
            return 503

    def retry(self, status, failures):
        """Permanent rejection and exhausted budgets must not cause retry storms.

        Waiting for the network and server errors have separate budgets.
        """
        delays = OFFLINE_DELAYS if status == OFFLINE else SERVER_DELAYS
        if status not in (OFFLINE, 429) and status < 500:
            return False
        if failures >= len(delays):
            return False
        return not self.stopping.wait(delays[failures])

    def run(self):
        """Drain accepted events until shutdown; no unbounded disk spool."""
        while not self.stopping.is_set() or not self.pending.empty():
            try:
                event = self.pending.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                self.deliver(event)
            finally:
                self.pending.task_done()

    def close(self, timeout=2):
        """Bound shutdown waiting even when the network is unavailable."""
        self.stopping.set()
        self.worker.join(timeout=min(timeout, 2))


class ErrorTransport(LogTransport):
    """Dependency-free error fallback using the same bounded HTTPS worker."""

    def capture_event(self, event):
        """Add protocol metadata to an already sanitized diagnostic event."""
        packet = {**event, "event_id": uuid.uuid4().hex, "timestamp": time.time(), "platform": "python"}
        packet["environment"] = self.settings.environment
        return self.submit(packet)

    def request(self, event):
        """Errors always use the DSN, even when analytics uses a custom Logs source."""
        payload = encode_json(event)
        body = envelope(self.settings.dsn, payload, {"type": "event", "length": len(payload)}, event["event_id"])
        return envelope_request(self.settings.dsn, body)
