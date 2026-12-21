"""Bounded background delivery to Better Stack's HTTPS Logs API."""

import http.client
import json
import logging
import queue
import threading
from urllib.parse import urlsplit

_LOG = logging.getLogger(__name__)


def create_transport(settings):
    """An unavailable worker disables Logs independently from error reporting."""
    if not settings.endpoint:
        return None
    try:
        return LogTransport(settings)
    except (RuntimeError, OSError):
        _LOG.error("Better Stack Logs unavailable: background worker could not start")
        return None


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
        host = urlsplit(self.settings.endpoint).hostname
        connection = http.client.HTTPSConnection(host, timeout=2)
        try:
            connection.request(
                "POST",
                "/",
                json.dumps(event, allow_nan=False).encode(),
                {"Content-Type": "application/json", "Authorization": f"Bearer {self.settings.token}"},
            )
            return connection.getresponse().status
        finally:
            connection.close()

    def deliver(self, event):
        """Retry transient failures at most twice, with interruptible backoff."""
        for attempt in range(3):
            status = self.attempt(event)
            if status == 202:
                self.delivered += 1
                return
            if not self.retry(status, attempt):
                break
        self.failed += 1
        if self.failed == 1:
            _LOG.warning("Better Stack Logs delivery failed; see telemetry counters")

    def attempt(self, event):
        """Map network failures onto the same bounded server-error retry policy."""
        try:
            return self.post(event)
        except (OSError, http.client.HTTPException):
            return 503

    def retry(self, status, attempt):
        """Permanent rejection and exhausted budgets must not cause retry storms."""
        if status != 429 and status < 500:
            return False
        if attempt == 2:
            return False
        return not self.stopping.wait(0.25 * (2**attempt))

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

    def close(self):
        """Bound shutdown waiting even when the network is unavailable."""
        self.stopping.set()
        self.worker.join(timeout=2)
