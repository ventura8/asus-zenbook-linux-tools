"""Privacy, opt-out and lifetime contracts for hardware telemetry."""

import http.client
import logging
import os
import threading
import unittest
from unittest.mock import MagicMock, patch

import sentry_sdk.transport

from bin import asus_telemetry as telemetry
from bin.asus_telemetry_config import Settings, load_settings, valid_destination
from bin.asus_telemetry_errors import create_client, error_event, scrub_event


class RecordingTransport(sentry_sdk.transport.Transport):
    """Capture real SDK envelopes at the external transport boundary."""

    def __init__(self):
        super().__init__()
        self.envelopes = []

    def capture_envelope(self, envelope):
        """Retain outgoing envelopes without making a network request."""
        self.envelopes.append(envelope)


class TelemetryContractsTests(unittest.TestCase):
    """Exercise the real reporter with only network and environment boundaries replaced."""

    def test_default_on_and_destination_validation(self):
        """Reporting is enabled without an opt-in flag; destinations remain validated."""
        with patch.dict(os.environ, {}, clear=True):
            settings = load_settings("hotkey")
            self.assertEqual(settings.component, "hotkey")
            self.assertTrue(valid_destination(settings.dsn, errors=True))
            self.assertEqual(settings.token, "")
            self.assertTrue(settings.logs_enabled)
        with patch.dict(os.environ, {"ASUS_TELEMETRY_ENABLED": "1"}, clear=True):
            self.assertEqual(load_settings("hotkey").component, "hotkey")
            with self.assertRaises(ValueError):
                load_settings("secret")
        for value in (
            "http://s1.eu.betterstackdata.com",
            "https://evil.com",
            "https://s1.eu.betterstackdata.com:444",
            "https://s1.eu.betterstackdata.com/?token=secret",
            "https://user@s1.eu.betterstackdata.com",
        ):
            self.assertFalse(valid_destination(value), value)
        self.assertTrue(valid_destination("https://s1.eu.betterstackdata.com"))
        self.assertTrue(valid_destination("https://abc@s1.eu.betterstackdata.com/1", errors=True))

    def test_explicit_destination_overrides_and_disabling(self):
        """Operators can disable either destination without restoring defaults."""
        fields = {"ASUS_BETTER_STACK_ENDPOINT": "", "ASUS_BETTER_STACK_TOKEN": "", "ASUS_BETTER_STACK_DSN": ""}
        with patch.dict(os.environ, fields, clear=True):
            settings = load_settings("hotkey")
            self.assertEqual((settings.endpoint, settings.token, settings.dsn), ("", "", ""))
            self.assertFalse(settings.logs_enabled)
        with patch.dict(os.environ, {"ASUS_TELEMETRY_ENABLED": "0", "ASUS_BETTER_STACK_DSN": "invalid"}, clear=True):
            self.assertIsNone(load_settings("hotkey"))

    def test_partial_or_invalid_config_fails_locally(self):
        """No token contents appear in configuration diagnostics."""
        for fields in (
            {"ASUS_BETTER_STACK_ENDPOINT": "https://evil.com"},
            {"ASUS_BETTER_STACK_TOKEN": "secret"},
            {"ASUS_BETTER_STACK_DSN": "not-a-dsn"},
            {"ASUS_BETTER_STACK_ENDPOINT": "https://s1.eu.betterstackdata.com", "ASUS_BETTER_STACK_TOKEN": "secret\n"},
        ):
            with patch.dict(os.environ, {"ASUS_TELEMETRY_ENABLED": "1", **fields}, clear=True):
                with self.assertRaises(ValueError):
                    load_settings("hotkey")
                with self.assertLogs("bin.asus_telemetry", level="ERROR") as captured:
                    self.assertIsNone(telemetry.start("hotkey"))
                self.assertNotIn("secret", str(captured.output))

    def test_field_allowlist_retains_numbers_only(self):
        """Paths, identifiers, text, key values and non-finite timings are excluded."""
        self.assertEqual(
            telemetry.safe_fields(
                {"feature": "fan-toggle", "outcome": "success", "duration_ms": 2.5, "username": "secret", "key": "KEY_A"}
            ),
            {"feature": "fan-toggle", "outcome": "success", "duration_ms": 2.5},
        )
        for duration in (-1, float("nan"), float("inf"), "123"):
            self.assertEqual(telemetry.safe_fields({"duration_ms": duration, "feature": []}), {})
        self.assertEqual(telemetry.safe_fields({"duration_ms": 9999999}), {"duration_ms": 3600000})

    def test_error_has_no_message_paths_or_locals(self):
        """Keep type/errno and stack locations, never the exception's user data."""
        event = {}
        try:
            raise PermissionError(13, "token=secret /home/alice/private.png")
        except PermissionError as error:
            event = error_event(Settings("hotkey", "1.0.13"), "daemon.failed", error)
        self.assertEqual(event["tags"]["errno"], "13")
        self.assertNotIn("secret", str(event))
        self.assertNotIn("alice", str(event))
        self.assertIn("PermissionError", str(event))
        self.assertEqual(scrub_event({**event, "user": {"ip": "secret"}, "extra": {}, "server_name": "secret"}, {}), event)

    def test_real_sdk_accepts_sanitized_event(self):
        """The SDK serializes the actual event without adding private context."""
        transport = RecordingTransport()
        settings = Settings("verification", "1.0.13", dsn="https://abc@s1.eu.betterstackdata.com/1")
        client = create_client(settings)
        self.assertIsNotNone(client)
        client.transport = transport
        client.capture_event(error_event(settings, "verification.failed", ValueError("secret")))
        self.assertEqual(len(transport.envelopes), 1)
        payload = transport.envelopes[0].items[0].get_event()
        self.assertNotIn("secret", str(payload))
        self.assertNotIn("server_name", payload)
        self.assertEqual(payload["environment"], "verification")
        location = logging.LogRecord(
            "asus_hotkey_daemon", logging.WARNING, "/home/private/asus_hotkey_daemon.py", 9, "%s", ("secret",), None, func="main"
        )
        report = error_event(settings, "runtime.warning", location=location)
        self.assertEqual(report["stacktrace"]["frames"][0]["filename"], "asus_hotkey_daemon.py")
        self.assertNotIn("private", str(report))
        client.close(timeout=0)

    def test_budget_and_identity_deduplication(self):
        """Bound repeating error classes and total traffic without resetting on each event."""
        reporter = telemetry.Telemetry(Settings("hotkey", "1.0.13"))
        for _ in range(3):
            self.assertTrue(reporter.allowed("error:daemon.failed:ValueError"))
        self.assertFalse(reporter.allowed("error:daemon.failed:ValueError"))
        for _ in range(57):
            self.assertTrue(reporter.allowed("helper.completed"))
        self.assertFalse(reporter.allowed("helper.completed"))
        reporter.lifecycle["window"] -= 61
        self.assertTrue(reporter.allowed("helper.completed"))
        self.assertFalse(reporter.event("unknown", token="secret"))
        reporter.failure("unknown")
        reporter.close()

    def test_disabled_wrapper_preserves_return_and_hooks(self):
        """Disabled reporting does not allocate a reporter or alter thread hooks."""
        original = threading.excepthook
        with patch.dict(os.environ, {"ASUS_TELEMETRY_ENABLED": "0"}, clear=True), patch.object(telemetry, "Telemetry") as reporter:
            wrapped = telemetry.observed_daemon("hotkey")(lambda: 7)
            self.assertEqual(wrapped(), 7)
            reporter.assert_not_called()
        self.assertIs(threading.excepthook, original)

    def test_enabled_wrapper_restores_hooks_and_exit_status(self):
        """Telemetry cleanup does not swallow failures, exits or cancellations."""
        original = threading.excepthook
        for error in (ValueError("secret"), SystemExit(4), SystemExit(0), KeyboardInterrupt()):

            def fail(failure=error):
                raise failure

            daemon = telemetry.observed_daemon("hotkey")(fail)
            settings = patch.object(telemetry, "load_settings", return_value=Settings("hotkey", "1.0.13"))
            with settings, self.assertRaises(type(error)):
                daemon()
            self.assertIs(threading.excepthook, original)
        with patch.object(telemetry, "load_settings", return_value=Settings("hotkey", "1.0.13")):
            self.assertEqual(telemetry.observed_daemon("hotkey")(lambda: 9)(), 9)

    def test_warning_filter_does_not_format_sensitive_arguments(self):
        """Unrelated and telemetry-internal loggers cannot recurse into reporting."""
        reporter = telemetry.Telemetry(Settings("hotkey", "1.0.13"))
        for name in ("asus_hotkey_daemon", "asus_telemetry_transport", "unrelated"):
            record = logging.LogRecord(name, logging.WARNING, __file__, 1, "%s", ("secret",), None)
            reporter.emit(record)
        reporter.close()


class TelemetryDeliveryTests(unittest.TestCase):
    """Verify error deduplication and analytics using the actual clients."""

    def test_error_identity_and_success_separation(self):
        """Logging then raising the same exception sends only one error."""
        reporter = telemetry.Telemetry(Settings("hotkey", "1.0.13", dsn="https://abc@s1.eu.betterstackdata.com/1"))
        transport = RecordingTransport()
        reporter.errors.transport = transport
        error = ValueError("secret")
        reporter.failure("runtime.warning", error)
        reporter.failure("daemon.failed", error)
        reporter.failure("app.started")
        self.assertEqual(len(transport.envelopes), 1)
        reporter.close()

    def test_helper_outcomes_and_thread_hook(self):
        """Real lifecycle reports helper completion and restores the external hook."""
        connection = MagicMock()
        connection.getresponse.return_value.status = 202
        settings = Settings("hotkey", "1.0.13", "https://s1.eu.betterstackdata.com", "token", "https://abc@s1.eu.betterstackdata.com/1")
        with patch.object(http.client, "HTTPSConnection", return_value=connection), patch.object(threading, "excepthook") as old_hook:
            reporter = telemetry.Telemetry(settings)
            transport = RecordingTransport()
            reporter.errors.transport = transport

            def run():
                telemetry.report_helper("/private/asus-fan-toggle.sh", "success", 0)
                telemetry.report_helper("/private/asus-fan-toggle.sh", "failed", 0)
                reporter.emit(logging.LogRecord("asus_hotkey_daemon", logging.WARNING, __file__, 1, "%s", ("secret",), None))
                self.assertEqual(len(transport.envelopes), 1)
                arguments = threading.ExceptHookArgs((ValueError, ValueError("secret"), None, threading.current_thread()))
                threading.excepthook(arguments)
                return 42

            self.assertEqual(telemetry.run_observed(reporter, run, (), {}), 42)
            old_hook.assert_called_once()
        self.assertEqual(reporter.logs.delivered, 5)
        self.assertEqual(len(transport.envelopes), 2)
        self.assertNotIn("private", str(connection.request.call_args_list))
        telemetry.report_helper("private", "success", 0)

    def test_logs_budget_does_not_enqueue_after_limit(self):
        """Budget exhaustion is observable and never queues unbounded work."""
        connection = MagicMock()
        connection.getresponse.return_value.status = 202
        with patch.object(http.client, "HTTPSConnection", return_value=connection):
            reporter = telemetry.Telemetry(Settings("hotkey", "1.0.13", "https://s1.eu.betterstackdata.com", "token"))
            reporter.budget["app.started"] = 60
            self.assertFalse(reporter.event("app.started"))
            reporter.close()


class TelemetryLoggingTests(unittest.TestCase):
    """Enabling telemetry must preserve normal local daemon diagnostics."""

    def test_console_handler_is_initialized_before_reporting_handler(self):
        """The reporting handler must not prevent the daemon's basicConfig call."""
        root = logging.getLogger()
        original = root.handlers[:]
        original_level = root.level
        root.handlers = []
        try:
            with patch.object(telemetry, "load_settings", return_value=Settings("hotkey", "1.0.13")):
                telemetry.observed_daemon("hotkey")(lambda: None)()
            self.assertTrue(any(isinstance(handler, logging.StreamHandler) for handler in root.handlers))
        finally:
            root.handlers = original
            root.setLevel(original_level)
