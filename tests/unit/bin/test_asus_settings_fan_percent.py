"""Holding a fan percentage on a temporary sysfs tree with stand-in firmware."""

import importlib
import os
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.shared import fake_laptop as nodes
from tests.shared.fake_acpi import FakeFirmware
from tests.shared.fake_laptop import FakeLaptop

_BIN_DIR = Path(__file__).resolve().parents[3] / "bin"
if str(_BIN_DIR) not in sys.path:
    sys.path.insert(0, str(_BIN_DIR))

core_module = importlib.import_module("asus_settings_core")
duty = importlib.import_module("asus_fan_duty")
follower = importlib.import_module("asus_settings_follower")
hardware_module = importlib.import_module("asus_settings_hardware")
percent_module = importlib.import_module("asus_settings_fan_percent")
store_module = importlib.import_module("asus_settings_store")

CURVE = {"quiet": 0, "balanced": 60, "full": 85}


class TestHeatGuard(unittest.TestCase):
    """When the fixed speed must give way."""

    def setUp(self):
        """A clock the test controls."""
        self.now = 0
        self.guard = percent_module.HeatGuard(lambda: self.now)

    def sample(self, temperature, now=0):
        """One reading at a given time."""
        self.now = now
        return self.guard.sample(temperature)

    def test_short_spikes_are_ignored(self):
        """One critical sample is normal under load; two in a row are not."""
        self.assertEqual([self.sample(value) for value in (99, 90, 99, 98)], [False, False, False, True])

    def test_average_counts(self):
        """Ten seconds around 95 °C are too much, around 94 °C are not."""
        self.assertFalse(any(self.sample(value) for value in (97, 91) * 10))
        self.guard.reset()
        self.assertEqual([self.sample(value) for value in (97, 93) * 5], [False] * 9 + [True])

    def test_fixed_speed_returns_after_staying_cool(self):
        """Ten seconds below 88 °C without a break."""
        self.sample(99)
        samples = ((99, 0), (87, 1), (89, 5), (87, 6), (87, 15), (87, 16))
        self.assertEqual([self.sample(*sample) for sample in samples], [True, True, True, True, True, False])


class PercentTestCase(unittest.TestCase):
    """The real core with a quick heat check."""

    def setUp(self):
        """Build a laptop with the firmware control."""
        self.laptop = FakeLaptop(self)
        self.now = 1000.0
        self._replace(patch.dict(os.environ, self.laptop.environment))
        self._replace(patch.object(percent_module, "CHECK_SECONDS", 0.05))
        self._replace(patch.object(duty.FirmwareDuty, "interval", 0.02))
        self._replace(patch.object(duty.PwmDuty, "interval", 0.02))
        self.prepare()
        self.core = self.new_core()

    def prepare(self):
        """Add the control under test."""
        self.firmware = FakeFirmware(self, self.laptop)

    def _replace(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def new_core(self):
        """A core as created after a service restart."""
        core = core_module.SettingsCore(hardware_module.Hardware(), store_module.SettingsStore(), lambda: self.now, lambda: self.now)
        self.addCleanup(core.stop)
        return core

    def wait(self, condition, what):
        """Give the worker thread a few seconds."""
        event = threading.Event()
        for _ in range(500):
            if condition():
                return
            event.wait(0.01)
        self.fail(f"no {what}")

    def override(self):
        """The full-speed file."""
        return self.laptop.number(nodes.FAN_OVERRIDE)

    def saved(self):
        """What a restart would load."""
        return store_module.SettingsStore().load()


class TestFirmwarePercent(PercentTestCase):
    """The firmware takes the fan back by itself, so the value is repeated."""

    def test_speed_is_held_and_changed(self):
        """The firmware's own steps are overwritten."""
        self.core.set_fan_percent(True, 70)
        self.assertEqual(self.firmware.duty, 178)
        self.assertEqual(self.firmware.step(), 255, "a step towards zero stops the fan")
        self.wait(lambda: self.firmware.duty == 178, "repeated write")
        self.core.set_fan_percent(True, 40)
        self.wait(lambda: self.firmware.duty == 102, "new speed")
        state = self.core.state()
        self.assertEqual((state["fan_percent"], state["fan_percent_enabled"]), (40, True))
        self.assertTrue(self.core.needs_ticks)
        self.core.tick()
        self.assertTrue(self.core.state()["fan_percent_enabled"])

    def test_heat_brings_full_speed_until_it_has_cooled(self):
        """The heat check needs no help from the service's timer."""
        self.core.set_fan_percent(True, 40)
        self.laptop.set_temperature(99)
        self.wait(self._quiet, "end of the writes")
        self.assertEqual(self.firmware.step(), 255)
        self.laptop.set_temperature(60)

        def cooled():
            self.now += 6
            return self.firmware.duty == 102

        self.wait(cooled, "return to the fixed speed")
        self.assertEqual(self.firmware.step(), 255)

    def test_usual_working_heat_keeps_the_fixed_speed(self):
        """85-95 °C is normal for these processors."""
        self.core.set_fan_percent(True, 40)
        self.laptop.set_temperature(94)
        threading.Event().wait(0.8)
        self.firmware.step()
        self.wait(lambda: self.firmware.duty == 102, "repeated write")

    def test_lost_sensor_leaves_the_fan_to_the_firmware(self):
        """Without a temperature nothing may be held."""
        with self.assertLogs("asus_settings_fan_percent", "WARNING"):
            self.core.set_fan_percent(True, 40)
            self.laptop.remove(nodes.TEMPERATURE)
            self.wait(self._quiet, "end of the writes")
        self.assertEqual(self.override(), 2)
        self.laptop.set_temperature(50)
        count = len(self.firmware.commands)
        self.wait(lambda: len(self.firmware.commands) > count, "writes with the sensor back")

    def _quiet(self):
        count = len(self.firmware.commands)
        threading.Event().wait(0.15)
        return len(self.firmware.commands) == count

    def test_fan_key_wins(self):
        """A profile chosen elsewhere ends the fixed speed for good."""
        self.core.set_fan_percent(True, 40)
        self.laptop.write(nodes.FAN_PROFILE, 1)

        def ended():
            self.core.tick()
            return not self.core.state()["fan_percent_enabled"]

        self.wait(ended, "end of the fixed speed")
        self.assertEqual(self.override(), 2)
        self.assertFalse(self.saved().fan_percent_enabled)
        self.assertFalse(follower.curve_marker().exists())
        self.core.set_fan_percent(True, 50)
        self.assertEqual(self.firmware.duty, 128)

    def test_change_of_full_speed_elsewhere_is_kept(self):
        """The fan key switches full speed off by itself."""
        self.core.set_fan_percent(True, 40)
        self.laptop.write(nodes.FAN_OVERRIDE, 2)
        self.wait(lambda: not self.core.fan.percent.tick(), "end of the fixed speed")
        self.assertEqual(self.override(), 2)

    def test_lost_control_is_reported_and_ends(self):
        """A firmware that stops obeying gets its fan back."""
        self.core.set_fan_percent(True, 40)
        with self.assertLogs("asus_settings_fan_percent", "WARNING"):
            self.firmware.fault = "deaf"
            self.firmware.duty = 0
            self.wait(lambda: not self.core.fan.percent.tick(), "end of the fixed speed")
        self.core.set_fan_percent(False, 40)
        self.assertEqual(self.override(), 2)

    def test_refused_start_changes_nothing(self):
        """The caller learns about it, and nothing is saved."""
        self.firmware.fault = "deaf"
        with self.assertRaises(hardware_module.HardwareError):
            self.core.set_fan_percent(True, 40)
        self.assertFalse(self.core.state()["fan_percent_enabled"])
        self.assertFalse(self.saved().fan_percent_enabled)
        self.assertFalse(follower.curve_marker().exists())

    def test_values_out_of_range_are_refused(self):
        """Too slow a fan can stop altogether."""
        for percent in (0, 29, 101):
            with self.assertRaises(core_module.InvalidRequest):
                self.core.set_fan_percent(True, percent)

    def test_only_one_way_of_cooling_at_a_time(self):
        """Curve, fixed speed and modes replace each other."""
        self.core.set_fan_curve(True, CURVE)
        self.core.set_fan_percent(True, 40)
        self.assertFalse(self.core.state()["curve_enabled"])
        self.core.set_fan_curve(False, CURVE)
        self.assertTrue(self.core.state()["fan_percent_enabled"])
        self.core.set_fan_curve(True, CURVE)
        self.assertFalse(self.core.state()["fan_percent_enabled"])
        self.core.set_fan_percent(True, 40)
        self.core.set_fan_mode("full")
        self.assertFalse(self.saved().fan_percent_enabled)
        self.assertEqual(self.override(), 0)

    def test_sleep_and_restart_bring_it_back(self):
        """Paused while asleep, saved across a restart."""
        self.core.set_fan_percent(True, 40)
        self.core.suspend()
        self.assertFalse(self.core.fan.percent.active)
        self.core.resume()
        self.assertTrue(self.core.fan.percent.active)
        self.core.stop()
        self.firmware.duty = 0
        core = self.new_core()
        core.start()
        self.assertEqual(self.firmware.duty, 102)
        core.set_fan_percent(False, 45)
        self.assertEqual((self.saved().fan_percent, self.saved().fan_percent_enabled), (45, False))


class TestKernelPercent(PercentTestCase):
    """The driver keeps the value, so it must be taken out of manual mode again."""

    def prepare(self):
        """Offer pwm1."""
        self.laptop.write(nodes.FAN_DUTY, 90)

    def test_fan_key_ends_manual_mode(self):
        """The key itself only ends full speed."""
        self.core.set_fan_percent(True, 40)
        self.assertEqual((self.override(), self.laptop.number(nodes.FAN_DUTY)), (1, 102))
        self.laptop.write(nodes.FAN_PROFILE, 1)
        self.wait(lambda: self.override() == 2, "automatic control")
        self.wait(lambda: not self.core.fan.percent.tick(), "end of the fixed speed")

    def test_unreachable_fan_is_logged(self):
        """Nothing can be written any more, and the service survives."""
        with self.assertLogs("asus_settings_fan_percent", "WARNING") as logs:
            self.core.set_fan_percent(True, 40)
            with patch.object(hardware_module.Hardware, "set_automatic_fan", side_effect=hardware_module.HardwareError("gone")):
                self.laptop.remove(nodes.FAN_DUTY)
                self.wait(lambda: not self.core.fan.percent.tick(), "end of the fixed speed")
        self.assertIn("could not be returned", logs.output[-1])


class TestWithoutControl(PercentTestCase):
    """Laptops with whole fan modes only."""

    def prepare(self):
        """Nothing to add."""

    def test_option_is_absent(self):
        """Not shown, not accepted, not restored."""
        self.assertNotIn("fan_percent", self.core.state())
        with self.assertRaises(core_module.InvalidRequest):
            self.core.set_fan_percent(True, 40)
        store_module.SettingsStore().save(store_module.SavedSettings(fan_percent_enabled=True))
        core = self.new_core()
        core.start()
        self.assertFalse(core.state()["fan_percent_enabled"])


if __name__ == "__main__":
    unittest.main()
