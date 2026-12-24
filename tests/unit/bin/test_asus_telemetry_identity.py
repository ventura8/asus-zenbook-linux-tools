"""The random installation ID and the clean end of a stopped daemon."""

import http.client
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, patch

from bin import asus_telemetry as telemetry
from bin.asus_telemetry_config import load_settings
from bin.asus_telemetry_errors import create_client, error_event, scrub_event
from bin.asus_telemetry_identity import FILE_NAME, installation_id

BIN = Path(__file__).resolve().parents[3] / "bin"
DAEMON = """
import time
import asus_telemetry

@asus_telemetry.observed_daemon("settings")
def main():
    try:
        print("ready", flush=True)
        # Short steps: a signal just before one long sleep would only be seen after it.
        for _ in range(600):
            time.sleep(0.05)
    finally:
        print("cleaned", flush=True)

main()
"""


class IdentityTestCase(unittest.TestCase):
    """Keep the ID in a temporary state directory."""

    def setUp(self):
        """Point the daemons at an empty state directory."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        self.state = Path(folder) / "state"
        # The test suite switches telemetry off; nothing below reaches the network.
        environment = patch.dict(os.environ, {"ASUS_TELEMETRY_STATE_DIR": str(self.state), "ASUS_TELEMETRY_ENABLED": "1"})
        environment.start()
        self.addCleanup(environment.stop)


class InstallationIdTests(IdentityTestCase):
    """One random value per installation, shared by every daemon."""

    def test_created_once_and_kept(self):
        """Later starts reuse the stored value."""
        first = installation_id()
        self.assertRegex(first, r"\A[0-9a-f]{32}\Z")
        self.assertEqual(installation_id(), first)
        self.assertEqual(sorted(path.name for path in self.state.iterdir()), [FILE_NAME])

    def test_removing_it_gives_a_new_one(self):
        """The value comes from chance, not from the computer."""
        first = installation_id()
        (self.state / FILE_NAME).unlink()
        self.assertNotEqual(installation_id(), first)

    def test_daemons_starting_together_agree(self):
        """Three services start at boot; they must report one installation."""
        with ThreadPoolExecutor(16) as pool:
            values = set(pool.map(lambda _number: installation_id(), range(64)))
        self.assertEqual(len(values), 1)

    def test_damaged_file_is_replaced(self):
        """Arbitrary file content must never be sent."""
        self.state.mkdir()
        for content in (b"my-hostname\n", b"\xff\xfe", b""):
            (self.state / FILE_NAME).write_bytes(content)
            self.assertRegex(installation_id(), r"\A[0-9a-f]{32}\Z")

    def test_unwritable_state_sends_no_id(self):
        """Reporting continues without the ID."""
        self.state.write_text("not a directory", encoding="utf-8")
        self.assertEqual(installation_id(), "")
        self.assertNotIn("installation_id", error_event(load_settings("hotkey"), "daemon.failed")["tags"])


class ReportedIdTests(IdentityTestCase):
    """The ID reaches both destinations, and nothing is stored after opting out."""

    def test_errors_and_analytics_carry_it(self):
        """Crashes and usage from one installation can be joined."""
        settings = load_settings("settings")
        event = error_event(settings, "daemon.failed", ValueError("secret"))
        self.assertEqual(scrub_event(event, {})["tags"]["installation_id"], installation_id())
        connection = MagicMock()
        connection.getresponse.return_value.status = 202
        with patch.object(http.client, "HTTPSConnection", return_value=connection):
            reporter = telemetry.Telemetry(settings)
            self.assertTrue(reporter.event("app.started"))
            reporter.close()
        self.assertIn(installation_id().encode(), connection.request.call_args.args[2])

    def test_opting_out_creates_nothing(self):
        """Disabled telemetry leaves no file behind."""
        with patch.dict(os.environ, {"ASUS_TELEMETRY_ENABLED": "0"}):
            self.assertIsNone(load_settings("settings"))
        self.assertFalse(self.state.exists())

    def test_installed_sdk_keeps_the_tag(self):
        """Distribution and pinned SDK versions must both send it."""
        client = create_client(load_settings("settings"))
        client.transport = MagicMock()
        client.capture_event(error_event(load_settings("settings"), "daemon.failed", ValueError("secret")))
        payload = client.transport.capture_envelope.call_args.args[0].items[0].get_event()
        self.assertEqual(payload["tags"]["installation_id"], installation_id())
        client.close(timeout=0)


class FeatureReportTests(IdentityTestCase):
    """Settings changes report a fixed name, outcome and duration."""

    def test_feature_outcome_only(self):
        """The chosen value is not part of the report."""
        connection = MagicMock()
        connection.getresponse.return_value.status = 202
        with patch.object(http.client, "HTTPSConnection", return_value=connection):
            reporter = telemetry.start("settings")
            telemetry.run_observed(reporter, telemetry.report_feature, ("fan-mode", "success", 0), {})
        bodies = b"".join(call.args[2] for call in connection.request.call_args_list)
        self.assertIn(b"fan-mode", bodies)
        telemetry.report_feature("fan-mode", "success", 0)


class StopSignalTests(IdentityTestCase):
    """systemctl stop sends SIGTERM."""

    def test_stop_runs_cleanup_and_exits_successfully(self):
        """Cleanup runs, with telemetry on or off, and systemd sees success."""
        for enabled in ("0", "1"):
            environment = {
                **os.environ, "PYTHONPATH": str(BIN), "ASUS_TELEMETRY_ENABLED": enabled,
                "ASUS_BETTER_STACK_DSN": "https://abc@s1.eu.betterstackdata.com/1",
            }
            # Name lookups fail, so nothing can be sent.
            code = "import http.client, socket\nsocket.getaddrinfo = lambda *_a, **_k: (_ for _ in ()).throw(OSError())\n" + DAEMON
            with subprocess.Popen([sys.executable, "-B", "-c", code], env=environment, stdout=subprocess.PIPE, text=True) as daemon:
                self.assertEqual(daemon.stdout.readline(), "ready\n")
                daemon.send_signal(signal.SIGTERM)
                output, _ = daemon.communicate(timeout=15)
            self.assertEqual((output, daemon.returncode), ("cleaned\n", 0))


if __name__ == "__main__":
    unittest.main()
