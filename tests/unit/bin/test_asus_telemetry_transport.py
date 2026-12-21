"""Network boundary tests for bounded delivery, backoff and shutdown."""

import http.client
import threading
import unittest
from unittest.mock import MagicMock, patch

from bin.asus_telemetry_config import Settings
from bin.asus_telemetry_transport import LogTransport, create_transport

SETTINGS = Settings("verification", "1.0.13", "https://s1.eu.betterstackdata.com", "secret")


class LogTransportTests(unittest.TestCase):
    """Real queue and worker tests with only HTTPS replaced."""

    def test_delivery_is_background_and_authorized(self):
        """Valid requests receive 202 and credentials never enter the event body."""
        connection = MagicMock()
        connection.getresponse.return_value.status = 202
        with patch.object(http.client, "HTTPSConnection", return_value=connection):
            transport = LogTransport(SETTINGS)
            self.assertTrue(transport.submit({"event": "app.started"}))
            transport.pending.join()
            transport.close()
        self.assertEqual(transport.delivered, 1)
        call = connection.request.call_args.args
        self.assertNotIn(b"secret", call[2])
        self.assertEqual(call[3]["Authorization"], "Bearer secret")
        self.assertFalse(transport.submit({}))

    def test_permanent_rejections_do_not_retry(self):
        """Quota, authentication, redirect and malformed data errors stop immediately."""
        for status in (301, 402, 403, 406):
            connection = MagicMock()
            connection.getresponse.return_value.status = status
            with patch.object(http.client, "HTTPSConnection", return_value=connection):
                transport = LogTransport(SETTINGS)
                with self.assertLogs("bin.asus_telemetry_transport", level="WARNING"):
                    transport.deliver({"event": "app.started"})
                transport.close()
            self.assertEqual(connection.request.call_count, 1)
            self.assertEqual(transport.failed, 1)

    def test_transient_failures_are_bounded(self):
        """A 429 and server failure retry twice; a successful retry counts once."""
        connection = MagicMock()
        responses = [MagicMock(status=value) for value in (429, 503, 202)]
        connection.getresponse.side_effect = responses
        with patch.object(http.client, "HTTPSConnection", return_value=connection):
            transport = LogTransport(SETTINGS)
            transport.deliver({})
            transport.close()
        self.assertEqual(connection.request.call_count, 3)
        self.assertEqual(transport.delivered, 1)

    def test_network_failure_still_closes_connection(self):
        """Offline delivery ends with a local diagnostic and bounded failure count."""
        connection = MagicMock()
        connection.request.side_effect = OSError("private network details")
        with patch.object(http.client, "HTTPSConnection", return_value=connection):
            transport = LogTransport(SETTINGS)
            with self.assertLogs("bin.asus_telemetry_transport", level="WARNING") as captured:
                transport.deliver({})
            transport.close()
        self.assertEqual(connection.close.call_count, 3)
        self.assertNotIn("private", str(captured.output))
        self.assertEqual(transport.failed, 1)

    def test_queue_overflow_drops_without_blocking_producer(self):
        """A stuck network cannot grow the queue beyond 128 records."""
        entered = threading.Event()
        release = threading.Event()
        connection = MagicMock()

        def request(*_args):
            entered.set()
            release.wait(timeout=5)

        connection.request.side_effect = request
        connection.getresponse.return_value.status = 202
        with patch.object(http.client, "HTTPSConnection", return_value=connection):
            transport = LogTransport(SETTINGS)
            try:
                self.assertTrue(transport.submit({}))
                self.assertTrue(entered.wait(timeout=2))
                for _ in range(128):
                    self.assertTrue(transport.submit({}))
                self.assertFalse(transport.submit({}))
                self.assertEqual(transport.dropped, 1)
            finally:
                release.set()
                transport.close()


class LogStartupTests(unittest.TestCase):
    """Failure to allocate a background worker must not abort hardware startup."""

    def test_worker_start_failure_is_reported_locally(self):
        """Use the real transport with only the threading boundary failing."""
        with (
            patch.object(threading.Thread, "start", side_effect=RuntimeError("private detail")),
            self.assertLogs("bin.asus_telemetry_transport", level="ERROR") as captured,
        ):
            self.assertIsNone(create_transport(SETTINGS))
        self.assertNotIn("private", str(captured.output))
        self.assertIsNone(create_transport(Settings("hotkey", "1.0.13")))
