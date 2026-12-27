"""A private D-Bus and the real settings service running on it."""

import os
import select
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

from gi.repository import Gio, GLib

REPO_ROOT = Path(__file__).resolve().parents[2]
BUS_NAME = "org.github.ventura8.AsusZenBook"
OBJECT_PATH = "/org/github/ventura8/AsusZenBook"
START_SECONDS = 15
CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:dir={directory}</listen>
  <servicedir>{directory}/services</servicedir>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/><allow own="*"/>
  </policy>
</busconfig>
"""


def stop_process(process):
    """End a child started by a test and release its pipes."""
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    if process.stdout is not None:
        process.stdout.close()


def _stop_process(pid):
    # The service gives up its name before it puts the hardware back, so wait for its exit.
    process = os.pidfd_open(pid)
    try:
        os.kill(pid, signal.SIGTERM)
        if not select.select([process], [], [], 10)[0]:
            raise TimeoutError(f"process {pid} did not stop")
    finally:
        os.close(process)


def _start_daemon(command, log):
    # Activation messages, also of failures a test wants, stay out of the test output.
    with log.open("w", encoding="utf-8") as stream:
        return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=stream, text=True)


class PrivateBus:
    """One message bus with a polkit stand-in; it serves as system and session bus."""

    def __init__(self, directory):
        self._answer = Path(directory) / "polkit-answer"
        self.allow("yes")
        # Our own service directory only: nothing from the host desktop may start here.
        self._services = Path(directory) / "services"
        self._services.mkdir()
        config = Path(directory) / "bus.conf"
        config.write_text(CONFIG.format(directory=directory), encoding="utf-8")
        command = ["dbus-daemon", f"--config-file={config}", "--nofork", "--nopidfile", "--print-address=1"]
        self._daemon = _start_daemon(command, Path(directory) / "bus.log")
        self.address = self._daemon.stdout.readline().strip()
        self.connection = Gio.DBusConnection.new_for_address_sync(
            self.address,
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None,
            None,
        )
        self.connection.set_exit_on_close(False)
        script = Path(__file__).with_name("fake_polkit.py")
        self._polkit = self._start([sys.executable, str(script), str(self._answer)])
        self.wait_for_name("org.freedesktop.PolicyKit1")

    def allow(self, verdict):
        """Let polkit answer "yes", "no" or "error" from now on."""
        self._answer.write_text(verdict, encoding="utf-8")

    @property
    def environment(self):
        """Point a program at this bus."""
        return {"DBUS_SYSTEM_BUS_ADDRESS": self.address, "DBUS_SESSION_BUS_ADDRESS": self.address}

    def _start(self, command, environment=None):
        merged = {**os.environ, **self.environment, **(environment or {})}
        return subprocess.Popen(command, env=merged)

    def start_service(self, laptop):
        """Run the installed entry point as systemd would and wait for its name."""
        service = self._start([sys.executable, str(REPO_ROOT / "bin/asus_settings_service.py")], laptop.environment)
        self.wait_for_name(BUS_NAME)
        return service

    def offer_service(self, laptop):
        """Let the bus start the service on request, as systemd does for the system bus."""
        settings = {**self.environment, **laptop.environment}
        assignments = [f"{name}={value}" for name, value in settings.items()]
        self._offer(["/usr/bin/env", *assignments, sys.executable, str(REPO_ROOT / "bin/asus_settings_service.py")])

    def offer_broken_service(self):
        """The bus knows the service, but it exits at once."""
        self._offer(["/bin/false"])

    def _offer(self, command):
        text = f"[D-BUS Service]\nName={BUS_NAME}\nExec={shlex.join(command)}\n"
        (self._services / f"{BUS_NAME}.service").write_text(text, encoding="utf-8")
        self._ask_bus("ReloadConfig")

    def withdraw_service(self):
        """Forget the offer and stop a service the bus has started."""
        (self._services / f"{BUS_NAME}.service").unlink(missing_ok=True)
        self._ask_bus("ReloadConfig")
        self.stop_started_service()

    def stop_started_service(self):
        """Stop the running service without withdrawing the offer."""
        if self.has_name(BUS_NAME):
            pid = self._ask_bus("GetConnectionUnixProcessID", BUS_NAME)[0]
            _stop_process(pid)
            self.wait_for_name(BUS_NAME, False)

    def _ask_bus(self, method, *names):
        reply = self.connection.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            method,
            GLib.Variant("(s)", names) if names else None,
            None,
            Gio.DBusCallFlags.NONE,
            5000,
            None,
        )
        return reply.unpack()

    def has_name(self, name):
        """Whether somebody owns a bus name."""
        return self._ask_bus("NameHasOwner", name)[0]

    def wait_for_name(self, name, present=True):
        """Wait until a program is ready, or gone."""
        deadline = time.monotonic() + START_SECONDS
        while self.has_name(name) != present:
            if time.monotonic() > deadline:
                raise AssertionError(f"{name} did not become {'present' if present else 'absent'}")
            time.sleep(0.02)

    def call(self, method, *request):
        """Call the settings service like any other client."""
        parameters = GLib.Variant(request[0], request[1:]) if request else None
        reply = self.connection.call_sync(BUS_NAME, OBJECT_PATH, BUS_NAME, method, parameters, None, Gio.DBusCallFlags.NONE, 10000, None)
        return reply.unpack()

    def refusal(self, method, signature, *arguments):
        """The error name a refused call returns."""
        try:
            self.call(method, signature, *arguments)
        except GLib.Error as error:
            return Gio.dbus_error_get_remote_error(error)
        raise AssertionError(f"{method} was accepted")

    def close(self):
        """Stop everything this bus started."""
        self.connection.close_sync(None)
        stop_process(self._polkit)
        stop_process(self._daemon)
