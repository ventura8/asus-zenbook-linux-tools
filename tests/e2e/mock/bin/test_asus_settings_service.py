"""The settings service on a real message bus with a temporary sysfs tree."""

import importlib
import os
import shutil
import signal
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from gi.repository import Gio, GLib

from tests.shared import fake_laptop as nodes
from tests.shared.fake_acpi import FakeFirmware
from tests.shared.fake_laptop import FakeLaptop
from tests.shared.private_bus import BUS_NAME, PrivateBus, stop_process

_BIN_DIR = Path(__file__).resolve().parents[4] / "bin"
if str(_BIN_DIR) not in sys.path:
    sys.path.insert(0, str(_BIN_DIR))

service_module = importlib.import_module("asus_settings_service")

CURVE = {"quiet": 0, "balanced": 60, "full": 85}


class ServiceTestCase(unittest.TestCase):
    """Run the service's own main loop here while a second thread is the client."""

    def setUp(self):
        """Start a bus and prepare the laptop."""
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        self.bus = PrivateBus(directory)
        self.addCleanup(self.bus.close)
        self.laptop = FakeLaptop(self)
        environment = patch.dict(os.environ, self.laptop.environment)
        environment.start()
        self.addCleanup(environment.stop)
        for number in (signal.SIGTERM, signal.SIGINT):
            self.addCleanup(signal.signal, number, signal.getsignal(number))

    def connect(self):
        """A connection of the service's own."""
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        connection = Gio.DBusConnection.new_for_address_sync(self.bus.address, flags, None, None)
        connection.set_exit_on_close(False)
        self.addCleanup(connection.close_sync, None)
        return connection

    def serve(self, client):
        """Run the service until *client* has finished, then stop it like systemd."""
        problems = []

        def drive():
            try:
                self.bus.wait_for_name(BUS_NAME)
                client()
            except (AssertionError, GLib.Error, OSError) as error:
                problems.append(error)
            finally:
                os.kill(os.getpid(), signal.SIGTERM)

        thread = threading.Thread(target=drive)
        with patch.object(Gio, "bus_get_sync", return_value=self.connect()):
            thread.start()
            status = service_module.main()
        thread.join(10)
        if problems:
            raise problems[0]
        return status

    def wait_until(self, condition):
        """Give the service's timer a few seconds."""
        event = threading.Event()
        for _ in range(200):
            if condition():
                return
            event.wait(0.05)
        self.fail("the service did not react in time")


class TestSettingsServiceRequests(ServiceTestCase):
    """Every method, its refusals and its authorization."""

    def test_every_setting_reaches_the_hardware(self):
        """A client can read the state and change each control."""

        def client():
            (state,) = self.bus.call("GetState")
            self.assertEqual((state["fan_rpm"], state["temperature"]), (2400, 50.0))
            self.assertEqual(state["fan_modes"], ["quiet", "balanced", "performance", "full"])
            self.bus.call("SetFanMode", "(s)", "full")
            self.assertEqual(self.laptop.number(nodes.FAN_OVERRIDE), 0)
            self.bus.call("SetFanCurve", "(ba{si})", True, CURVE)
            self.assertEqual((self.laptop.number(nodes.FAN_PROFILE), self.laptop.number(nodes.FAN_OVERRIDE)), (2, 2))
            self.bus.call("SetBatteryLimit", "(i)", 60)
            self.bus.call("SetFullCharge", "(b)", True)
            self.assertEqual(self.laptop.number(nodes.BATTERY_LIMIT), 100)
            self.bus.call("SetFullCharge", "(b)", False)
            self.assertEqual(self.laptop.number(nodes.BATTERY_LIMIT), 60)
            self.bus.call("SetKeyboardBacklight", "(i)", 3)
            self.assertEqual(self.laptop.number(nodes.KEYBOARD), 3)
            self.bus.call("SetKeyboardTimeout", "(i)", 30)
            self.bus.call("SetScreenpad", "(i)", 100)
            self.assertEqual(self.laptop.number(nodes.SCREENPAD), 255)
            (state,) = self.bus.call("GetState")
            self.assertTrue(state["curve_enabled"])
            self.assertEqual((state["keyboard_timeout"], state["screenpad"], state["battery_limit"]), (30, 100, 60))

        self.assertEqual(self.serve(client), 0)

    @staticmethod
    def _stays_full(firmware):
        """Whether the service leaves the firmware's full speed alone."""
        firmware.step()
        threading.Event().wait(0.4)
        return firmware.duty == 255

    def test_fan_percentage(self):
        """Held through the firmware, full speed when hot, automatic after stopping."""
        firmware = FakeFirmware(self, self.laptop)

        def client():
            self.assertFalse(self.bus.call("GetState")[0]["fan_percent_enabled"])
            self.bus.call("SetFanPercent", "(bi)", True, 50)
            self.assertEqual(firmware.duty, 128)
            state = self.bus.call("GetState")[0]
            self.assertEqual((state["fan_percent"], state["fan_percent_enabled"]), (50, True))
            self.assertEqual(self.bus.refusal("SetFanPercent", "(bi)", True, 10), f"{BUS_NAME}.Error.Invalid")
            self.assertEqual(firmware.step(), 255)
            self.wait_until(lambda: firmware.duty == 128)
            self.laptop.set_temperature(99)
            self.wait_until(lambda: self._stays_full(firmware))

        self.assertEqual(self.serve(client), 0)
        self.assertEqual(self.laptop.number(nodes.FAN_OVERRIDE), 2)

    def test_processor_and_graphics_are_reported(self):
        """Readings cross the bus with their types; unknown hardware is simply empty."""

        def client():
            state = self.bus.call("GetState")[0]
            self.assertEqual((state["cpu"], state["gpus"]), ({}, []))
            self.laptop.add_processor()
            self.laptop.add_graphics_cards()
            self.assertEqual(self.bus.call("GetState")[0]["cpu"]["name"], "11th Gen Intel Core i9-11900H")
            intel, nvidia = self.bus.call("GetState")[0]["gpus"]
            self.assertEqual((intel["name"], intel["temperature"], intel["shared_sensor"]), ("Intel UHD Graphics", 50.0, True))
            self.assertEqual((nvidia["temperature"], nvidia["load"], nvidia["memory_total"]), (55.34, 7, 8192))

        self.assertEqual(self.serve(client), 0)

    def test_invalid_values_and_failing_hardware_are_told_apart(self):
        """The window can explain what happened."""

        def client():
            self.assertEqual(self.bus.refusal("SetFanMode", "(s)", "turbo"), f"{BUS_NAME}.Error.Invalid")
            self.assertEqual(self.bus.refusal("SetBatteryLimit", "(i)", 5), f"{BUS_NAME}.Error.Invalid")
            self.laptop.remove(nodes.SCREENPAD)
            self.assertEqual(self.bus.refusal("SetScreenpad", "(i)", 50), f"{BUS_NAME}.Error.Failed")

        with self.assertLogs("asus_settings_service", "WARNING"):
            self.assertEqual(self.serve(client), 0)

    def test_changes_need_polkit_but_reading_does_not(self):
        """A refusal and a missing answer both leave the hardware alone."""

        def client():
            for verdict in ("no", "error"):
                self.bus.allow(verdict)
                self.assertEqual(self.bus.refusal("SetFanMode", "(s)", "full"), f"{BUS_NAME}.Error.Denied")
                self.assertEqual(self.bus.call("GetState")[0]["fan_mode"], "balanced")
            self.assertEqual(self.laptop.number(nodes.FAN_OVERRIDE), 2)

        with self.assertLogs("asus_settings_service", "WARNING"):
            self.assertEqual(self.serve(client), 0)


class TestSettingsServiceLifetime(ServiceTestCase):
    """Timer, sleep, stop, crash and a second instance."""

    def _sleep_signal(self, going_down):
        self.bus.connection.emit_signal(
            None,
            "/org/freedesktop/login1",
            "org.freedesktop.login1.Manager",
            "PrepareForSleep",
            GLib.Variant("(b)", (going_down,)),
        )

    def _own_login_manager(self):
        self.bus.connection.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "RequestName",
            GLib.Variant("(su)", ("org.freedesktop.login1", 0)),
            None,
            Gio.DBusCallFlags.NONE,
            5000,
            None,
        )

    def test_curve_follows_heat_sleep_and_stop(self):
        """Full speed under load; firmware control asleep and after stopping."""

        def override():
            return self.laptop.number(nodes.FAN_OVERRIDE)

        def client():
            self._own_login_manager()
            self.bus.call("SetFanCurve", "(ba{si})", True, CURVE)
            self.laptop.set_temperature(96)
            self.wait_until(lambda: not override())
            self._sleep_signal(True)
            self.wait_until(lambda: override() == 2)
            self._sleep_signal(False)
            self.wait_until(lambda: not override())

        self.assertEqual(self.serve(client), 0)
        self.assertEqual(override(), 2)

    def test_a_broken_control_does_not_end_the_service(self):
        """Timer and sleep failures are logged and the service keeps answering."""

        def client():
            self._own_login_manager()
            self.bus.call("SetFullCharge", "(b)", True)
            self.bus.call("SetFanCurve", "(ba{si})", True, CURVE)
            self.laptop.set_temperature(96)
            self.wait_until(lambda: not self.laptop.number(nodes.FAN_OVERRIDE))
            self.laptop.remove(nodes.BATTERY_LIMIT)
            (self.laptop.sysfs / nodes.BATTERY_LIMIT).mkdir()
            self.laptop.write("class/power_supply/BAT0/capacity", 100)
            self.wait_until(lambda: any("periodic" in text for text in logs.output))
            self.bus.call("GetState")
            (self.laptop.sysfs / nodes.BATTERY_LIMIT).rmdir()
            self.laptop.write(nodes.BATTERY_LIMIT, 100)
            self.wait_until(lambda: self.laptop.number(nodes.BATTERY_LIMIT) == 80)

        with self.assertLogs("asus_settings_service", "WARNING") as logs:
            self.assertEqual(self.serve(client), 0)

    def test_a_key_press_lights_a_dark_keyboard(self):
        """The service watches a keyboard node while the idle time is set."""
        device = self.laptop.root / "event3"
        os.mkfifo(device)
        self.laptop.write("class/input/event3/device/capabilities/key", "fffffffffffffffe")

        def client():
            self.bus.call("SetKeyboardTimeout", "(i)", 1)
            self.wait_until(lambda: not self.laptop.number(nodes.KEYBOARD))
            with open(device, "wb", buffering=0) as keyboard:
                keyboard.write(b"key")
                self.wait_until(lambda: self.laptop.number(nodes.KEYBOARD) == 1)
            self.bus.call("SetKeyboardTimeout", "(i)", 0)

        core_module = importlib.import_module("asus_settings_core")
        with (
            patch.object(service_module, "DEVICE_ROOT", self.laptop.root),
            patch.object(core_module, "KEYBOARD_TIMEOUTS", (0, 1)),
        ):
            self.assertEqual(self.serve(client), 0)

    def test_second_instance_gives_up(self):
        """Two services must never drive the fan together."""
        first = self.bus.start_service(self.laptop)
        self.addCleanup(stop_process, first)
        with (
            self.assertLogs("asus_settings_service", "ERROR"),
            patch.object(Gio, "bus_get_sync", return_value=self.connect()),
        ):
            self.assertEqual(service_module.main(), 1)

    def test_killed_service_is_cleaned_up_by_the_stop_hook(self):
        """After SIGKILL the unit's stop hook hands the fan back."""
        service = self.bus.start_service(self.laptop)
        self.addCleanup(stop_process, service)
        self.laptop.set_temperature(96)
        self.bus.call("SetFanCurve", "(ba{si})", True, CURVE)
        self.assertEqual(self.laptop.number(nodes.FAN_OVERRIDE), 0)
        service.kill()
        service.wait(timeout=5)
        self.assertEqual(self.laptop.number(nodes.FAN_OVERRIDE), 0)
        with patch.object(sys, "argv", ["asus_settings_service.py", "--restore-auto"]):
            self.assertEqual(service_module.main(), 0)
        self.assertEqual(self.laptop.number(nodes.FAN_OVERRIDE), 2)
