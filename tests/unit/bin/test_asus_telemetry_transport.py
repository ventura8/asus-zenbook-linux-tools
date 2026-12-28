"""Network boundary tests for bounded delivery, backoff and shutdown."""

import http.client
import json
import threading
import unittest
from unittest.mock import MagicMock, PropertyMock, patch

from bin import asus_telemetry_transport
from bin.asus_telemetry_config import Settings
from bin.asus_telemetry_errors import create_client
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

    def test_events_wait_for_the_network_at_boot(self):
        """Wi-Fi that connects after the daemons started loses no event."""
        connection = MagicMock()
        connection.connect.side_effect = [OSError("no route")] * 6 + [None, None]
        connection.getresponse.return_value.status = 202
        with (
            patch.object(http.client, "HTTPSConnection", return_value=connection),
            patch.object(asus_telemetry_transport, "OFFLINE_DELAYS", (0.001,) * 6),
        ):
            transport = LogTransport(SETTINGS)
            self.assertTrue(transport.submit({"event": "app.started"}))
            self.assertTrue(transport.submit({"event": "helper.completed"}))
            transport.pending.join()
            transport.close()
        self.assertEqual((transport.delivered, transport.failed), (2, 0))
        self.assertEqual(connection.request.call_count, 2)
        self.assertGreater(sum(asus_telemetry_transport.OFFLINE_DELAYS), 240)

    def test_waiting_for_the_network_leaves_the_server_attempts(self):
        """A server that is busy once after a long wait is still asked again."""
        connection = MagicMock()
        connection.connect.side_effect = [OSError("no route")] * 6 + [None, None]
        type(connection.getresponse.return_value).status = PropertyMock(side_effect=[503, 202])
        with (
            patch.object(http.client, "HTTPSConnection", return_value=connection),
            patch.object(asus_telemetry_transport, "OFFLINE_DELAYS", (0.001,) * 6),
            patch.object(asus_telemetry_transport, "SERVER_DELAYS", (0.001,) * 2),
        ):
            transport = LogTransport(SETTINGS)
            transport.deliver({})
            transport.close()
        self.assertEqual((transport.delivered, transport.failed), (1, 0))

    def test_waiting_for_the_network_is_bounded(self):
        """A laptop that stays offline gives the event up."""
        connection = MagicMock()
        connection.connect.side_effect = OSError("no route")
        with (
            patch.object(http.client, "HTTPSConnection", return_value=connection),
            patch.object(asus_telemetry_transport, "OFFLINE_DELAYS", (0.001,) * 3),
        ):
            transport = LogTransport(SETTINGS)
            with self.assertLogs("bin.asus_telemetry_transport", level="WARNING"):
                transport.deliver({})
            transport.close()
        self.assertEqual(connection.connect.call_count, 4)
        self.assertEqual(connection.close.call_count, 4)
        self.assertEqual(transport.failed, 1)

    def test_shutdown_does_not_wait_for_the_network(self):
        """Stopping a daemon while offline stays fast."""
        waiting = threading.Event()
        connection = MagicMock()

        def refuse():
            waiting.set()
            raise OSError("no route")

        connection.connect.side_effect = refuse
        with (
            patch.object(http.client, "HTTPSConnection", return_value=connection),
            patch.object(asus_telemetry_transport, "OFFLINE_DELAYS", (60,)),
            self.assertLogs("bin.asus_telemetry_transport", level="WARNING"),
        ):
            transport = LogTransport(SETTINGS)
            transport.submit({})
            self.assertTrue(waiting.wait(timeout=2))
            transport.close()
            self.assertFalse(transport.worker.is_alive())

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


class PublicDsnTests(unittest.TestCase):
    """Default reporting works without a private Logs token or optional SDK."""

    def test_structured_logs_preserve_numeric_types_without_error_items(self):
        """The actual worker emits protocol-valid analytics and accepts HTTP 200."""
        settings = Settings("verification", "1.0.13", dsn="https://public@s1.eu.betterstackdata.com/1")
        event = {"dt": 123.5, "message": "helper.completed", "duration_ms": 12.5, "schema_version": 1, "component": "verification"}
        connection = MagicMock()
        connection.getresponse.return_value.status = 200
        with patch.object(http.client, "HTTPSConnection", return_value=connection):
            transport = create_transport(settings)
            self.assertTrue(transport.submit(event))
            transport.pending.join()
            transport.close()
        self.assertEqual(transport.delivered, 1)
        method, path, body, headers = connection.request.call_args.args
        self.assertEqual((method, path), ("POST", "/api/1/envelope/"))
        self.assertNotIn("Authorization", headers)
        self.assertIn("sentry_key=public", headers["X-Sentry-Auth"])
        _, item, payload = body.splitlines()
        self.assertEqual(json.loads(item)["type"], "log")
        self.assertEqual(json.loads(item)["length"], len(payload))
        log = json.loads(payload)["items"][0]
        self.assertEqual(log["attributes"]["duration_ms"], {"type": "double", "value": 12.5})
        self.assertEqual(log["attributes"]["schema_version"], {"type": "integer", "value": 1})
        self.assertEqual(log["attributes"]["component"], {"type": "string", "value": "verification"})
        self.assertEqual(log["body"], "helper.completed")

    def test_optional_sdk_absence_uses_independent_error_envelope(self):
        """A custom Logs source cannot redirect fallback errors or leak its token."""
        settings = Settings("verification", "1.0.13", SETTINGS.endpoint, SETTINGS.token, "https://public@s1.eu.betterstackdata.com/1")
        connection = MagicMock()
        connection.getresponse.return_value.status = 200
        with (
            patch("bin.asus_telemetry_errors.importlib.import_module", side_effect=ImportError),
            patch.object(http.client, "HTTPSConnection", return_value=connection),
        ):
            client = create_client(settings)
            self.assertTrue(client.capture_event({"message": "verification.failed", "level": "error"}))
            client.pending.join()
            client.close(timeout=2)
        _, path, body, headers = connection.request.call_args.args
        self.assertEqual(path, "/api/1/envelope/")
        self.assertNotIn("Authorization", headers)
        self.assertNotIn(b"secret", body)
        envelope, item, payload = [json.loads(line) for line in body.splitlines()]
        self.assertEqual(item["type"], "event")
        self.assertEqual(envelope["event_id"], payload["event_id"])
        self.assertEqual(payload["environment"], "verification")
        self.assertEqual(payload["platform"], "python")

    def test_logs_can_be_disabled_while_errors_remain_configured(self):
        """Disabling one channel must not silently restore its public default."""
        settings = Settings("hotkey", "1.0.13", dsn="https://public@s1.eu.betterstackdata.com/1", logs_enabled=False)
        self.assertIsNone(create_transport(settings))

    def test_fallback_worker_failure_does_not_break_hardware_startup(self):
        """No SDK and no worker remains a visible local failure, not a daemon crash."""
        with (
            patch("bin.asus_telemetry_errors.importlib.import_module", side_effect=ImportError),
            patch.object(threading.Thread, "start", side_effect=RuntimeError("private detail")),
            self.assertLogs("bin.asus_telemetry_errors", level="ERROR") as captured,
        ):
            self.assertIsNone(create_client(Settings("hotkey", "1.0.13", dsn="https://public@s1.eu.betterstackdata.com/1")))
        self.assertNotIn("private", str(captured.output))
