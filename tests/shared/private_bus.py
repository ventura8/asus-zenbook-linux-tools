"""A private D-Bus and the real settings service running on it."""

import os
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


def _start_daemon(command):
    return subprocess.Popen(command, stdout=subprocess.PIPE, text=True)


class PrivateBus:
    """One message bus with a polkit stand-in; it serves as system and session bus."""

    def __init__(self, directory):
        self._answer = Path(directory) / "polkit-answer"
        self.allow("yes")
        # No service directories: nothing from the host desktop may start here.
        config = Path(directory) / "bus.conf"
        config.write_text(CONFIG.format(directory=directory), encoding="utf-8")
        command = ["dbus-daemon", f"--config-file={config}", "--nofork", "--nopidfile", "--print-address=1"]
        self._daemon = _start_daemon(command)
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

    def has_name(self, name):
        """Whether somebody owns a bus name."""
        reply = self.connection.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "NameHasOwner",
            GLib.Variant("(s)", (name,)),
            None,
            Gio.DBusCallFlags.NONE,
            5000,
            None,
        )
        return reply.unpack()[0]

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
