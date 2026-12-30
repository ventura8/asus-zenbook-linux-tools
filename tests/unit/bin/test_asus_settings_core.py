"""Settings behaviour on a temporary sysfs tree."""

import importlib
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.shared import fake_laptop as nodes
from tests.shared.fake_laptop import FakeLaptop

_BIN_DIR = Path(__file__).resolve().parents[3] / "bin"
if str(_BIN_DIR) not in sys.path:
    sys.path.insert(0, str(_BIN_DIR))

core_module = importlib.import_module("asus_settings_core")
follower = importlib.import_module("asus_settings_follower")
hardware_module = importlib.import_module("asus_settings_hardware")
store_module = importlib.import_module("asus_settings_store")

CURVE = {"quiet": 0, "balanced": 60, "full": 85}


class SettingsTestCase(unittest.TestCase):
    """Real core and hardware access with a controllable clock."""

    def setUp(self):
        """Build a laptop and a service core for it."""
        self.laptop = FakeLaptop(self)
        environment = patch.dict(os.environ, self.laptop.environment)
        environment.start()
        self.addCleanup(environment.stop)
        self.now = 1000.0
        self.core = self.new_core()

    def new_core(self):
        """A core as created after a service restart."""
        return core_module.SettingsCore(hardware_module.Hardware(), store_module.SettingsStore(), lambda: self.now, lambda: self.now)

    def tick(self, count=1):
        """Let the service timer fire."""
        for _ in range(count):
            self.now += 2
            self.core.tick()

    def _saved(self):
        """What a restart would load."""
        return store_module.SettingsStore().load()


class TestFanModes(SettingsTestCase):
    """Fixed modes and their relation to the curve."""

    def test_every_mode_is_applied_and_reported(self):
        """Profiles go through power-profiles-daemon and end up in the firmware."""
        for mode, profile, override in (("quiet", 2, 2), ("performance", 1, 2), ("full", 1, 0), ("balanced", 0, 2)):
            self.core.set_fan_mode(mode)
            self.assertEqual(self.core.state()["fan_mode"], mode)
            self.assertEqual(self.laptop.number(nodes.FAN_PROFILE), profile)
            self.assertEqual(self.laptop.number(nodes.FAN_OVERRIDE), override)
        requests = self.laptop.profile_log.read_text(encoding="utf-8").split("\n")
        self.assertEqual(requests[:3], ["set power-saver", "set performance", "set balanced"])

    def test_unknown_or_missing_modes_are_refused(self):
        """Full speed needs the fan override node."""
        with self.assertRaises(core_module.InvalidRequest):
            self.core.set_fan_mode("turbo")
        self.laptop.remove(nodes.FAN_OVERRIDE)
        self.assertEqual(self.core.state()["fan_modes"], ["quiet", "balanced", "performance"])
        with self.assertRaises(core_module.InvalidRequest):
            self.core.set_fan_mode("full")
        with self.assertRaises(hardware_module.HardwareError):
            self.core.hardware.set_fan_mode("full")

    def test_fixed_mode_ends_the_curve_for_good(self):
        """The curve must not come back after a restart."""
        self.core.set_fan_curve(True, CURVE)
        self.core.set_fan_mode("performance")
        self.assertFalse(self.core.state()["curve_enabled"])
        self.assertFalse(self._saved().curve_enabled)
        self.assertFalse(follower.curve_marker().exists())


class TestFanCurve(SettingsTestCase):
    """The curve drives the fan and always lets go of it."""

    def setUp(self):
        """Start every test with the curve running at 50 °C."""
        super().setUp()
        self.core.set_fan_curve(True, CURVE)

    def _fan(self):
        return self.laptop.number(nodes.FAN_PROFILE), self.laptop.number(nodes.FAN_OVERRIDE)

    def test_fan_follows_temperature_up_and_down(self):
        """Quiet, full speed under load, quiet again after cooling."""
        self.assertEqual(self._fan(), (2, 2))
        self.assertTrue(self.core.needs_ticks)
        self.laptop.set_temperature(90)
        self.tick(2)
        self.assertEqual(self._fan(), (2, 0))
        self.laptop.set_temperature(45)
        self.tick(7)
        self.assertEqual(self._fan(), (2, 2))
        self.assertTrue(self.core.state()["curve_enabled"])

    def test_choice_made_elsewhere_wins(self):
        """The fan key or the power menu switches the curve off."""
        self.laptop.write(nodes.FAN_PROFILE, 1)
        self.tick()
        self.assertEqual(self._fan(), (1, 2))
        self.assertFalse(self.core.state()["curve_enabled"])
        self.assertFalse(self._saved().curve_enabled)
        self.assertFalse(self.core.needs_ticks)

    def test_lost_sensor_hands_the_fan_back_until_it_returns(self):
        """Full speed must not stick, and the warning appears once."""
        self.laptop.set_temperature(90)
        self.tick(2)
        self.laptop.remove(nodes.TEMPERATURE)
        with self.assertLogs("asus_settings_follower", "WARNING") as logs:
            self.tick(3)
        self.assertEqual(len(logs.records), 1)
        self.assertEqual(self._fan(), (2, 2))
        self.laptop.set_temperature(90)
        self.tick()
        self.assertEqual(self._fan(), (2, 0))

    def test_refused_step_ends_the_curve(self):
        """A control that disappears must not leave the curve half running."""
        self.laptop.remove(nodes.FAN_PROFILE)
        self.core.fan.curve.release()
        with self.assertLogs("asus_settings_follower", "WARNING"):
            self.core.resume()
        self.assertFalse(self.core.state()["curve_enabled"])
        self.assertFalse(self._saved().curve_enabled)

    def test_stop_and_sleep_release_the_fan_and_resume_restarts(self):
        """The firmware is in charge whenever the service is not."""
        self.laptop.set_temperature(90)
        self.tick(2)
        self.core.suspend()
        self.assertEqual(self._fan(), (2, 2))
        self.assertFalse(self.core.state()["curve_enabled"])
        self.core.resume()
        self.assertEqual(self._fan(), (2, 0))
        self.core.stop()
        self.assertEqual(self._fan(), (2, 2))
        self.assertFalse(follower.curve_marker().exists())

    def test_crash_cleanup_only_undoes_the_curves_own_override(self):
        """A full-speed choice made by the user stays."""
        self.laptop.set_temperature(90)
        self.tick(2)
        follower.restore_automatic_fan(hardware_module.Hardware())
        self.assertEqual(self._fan(), (2, 2))
        self.laptop.write(nodes.FAN_OVERRIDE, 0)
        follower.restore_automatic_fan(hardware_module.Hardware())
        self.assertEqual(self._fan(), (2, 0))

    def test_curve_returns_after_a_restart(self):
        """A saved, enabled curve starts with the service."""
        self.core.stop()
        self.core = self.new_core()
        self.core.start()
        self.assertTrue(self.core.state()["curve_enabled"])
        self.assertEqual(self._fan(), (2, 2))

    def test_invalid_curves_change_nothing(self):
        """Bad shape, and levels this laptop lacks."""
        for raw in ({"quiet": 0}, {"quiet": 0, "full": 200}):
            with self.assertRaises(core_module.InvalidRequest):
                self.core.set_fan_curve(True, raw)
        self.laptop.remove(nodes.FAN_OVERRIDE)
        with self.assertRaises(core_module.InvalidRequest):
            self.core.set_fan_curve(True, CURVE)
        self.assertEqual(self._saved().curve, CURVE)

    def test_idle_follower_ignores_ticks(self):
        """Nothing is driven once the curve is off."""
        self.core.set_fan_curve(False, CURVE)
        self.assertFalse(self.core.fan.curve.tick())


class TestBattery(SettingsTestCase):
    """Charge limit and one-time full charge."""

    def test_limit_is_applied_and_restored_after_boot(self):
        """Firmware may forget the limit; the service puts it back."""
        self.core.set_battery_limit(60)
        self.assertEqual(self.laptop.number(nodes.BATTERY_LIMIT), 60)
        self.laptop.write(nodes.BATTERY_LIMIT, 100)
        self.new_core().start()
        self.assertEqual(self.laptop.number(nodes.BATTERY_LIMIT), 60)
        for limit in (0, 59, 101):
            with self.assertRaises(core_module.InvalidRequest):
                self.core.set_battery_limit(limit)

    def test_full_charge_ends_when_full(self):
        """The previous limit returns, whatever it was."""
        self.laptop.write(nodes.BATTERY_LIMIT, 75)
        self.core.set_full_charge(True)
        state = self.core.state()
        self.assertEqual((state["battery_limit"], state["full_charge"]), (75, True))
        self.assertEqual(self.laptop.number(nodes.BATTERY_LIMIT), 100)
        self.tick()
        self.assertEqual(self.laptop.number(nodes.BATTERY_LIMIT), 100)
        self.laptop.write("class/power_supply/BAT0/capacity", 100)
        self.tick()
        self.assertEqual(self.laptop.number(nodes.BATTERY_LIMIT), 75)
        self.assertFalse(self.core.needs_ticks)

    def test_full_charge_ends_after_a_day_even_across_a_restart(self):
        """The deadline is wall-clock time and is saved."""
        self.core.set_full_charge(True)
        self.core = self.new_core()
        self.core.start()
        self.assertEqual(self.laptop.number(nodes.BATTERY_LIMIT), 100)
        self.now += 24 * 3600
        self.tick()
        self.assertEqual(self.laptop.number(nodes.BATTERY_LIMIT), 80)

    def test_full_charge_can_be_cancelled_and_needs_a_limit(self):
        """Cancelling twice is harmless; at 100% there is nothing to lift."""
        self.core.set_full_charge(True)
        self.core.set_full_charge(False)
        self.core.set_full_charge(False)
        self.assertEqual(self.laptop.number(nodes.BATTERY_LIMIT), 80)
        self.core.set_battery_limit(100)
        with self.assertRaises(core_module.InvalidRequest):
            self.core.set_full_charge(True)

    def test_health_needs_both_capacities(self):
        """Health and cycles vanish when the battery does not report them."""
        state = self.core.state()
        self.assertEqual((state["battery_health"], state["battery_cycles"]), (96, 137))
        self.laptop.remove("class/power_supply/BAT0/energy_full")
        self.laptop.write("class/power_supply/BAT0/cycle_count", 0)
        self.assertFalse({"battery_health", "battery_cycles"} & set(self.core.state()))

    def test_failed_restore_does_not_stop_the_others(self):
        """The curve still starts when the battery limit is refused."""
        self.core.set_battery_limit(60)
        self.core.set_fan_curve(True, CURVE)
        self.laptop.write(nodes.BATTERY_LIMIT, 100)
        real_write = Path.write_text

        def write(path, *args, **kwargs):
            if path.name == "charge_control_end_threshold":
                raise OSError("refused by firmware")
            return real_write(path, *args, **kwargs)

        core = self.new_core()
        with patch.object(Path, "write_text", write), self.assertLogs("asus_settings_core", "WARNING"):
            core.start()
        self.assertTrue(core.state()["curve_enabled"])


class TestLights(SettingsTestCase):
    """Keyboard backlight, idle switch-off and ScreenPad."""

    def test_keyboard_level_and_limits(self):
        """Only levels the keyboard has are accepted."""
        self.core.set_keyboard_backlight(3)
        self.assertEqual(self.laptop.number(nodes.KEYBOARD), 3)
        for level in (-1, 4):
            with self.assertRaises(core_module.InvalidRequest):
                self.core.set_keyboard_backlight(level)

    def test_keyboard_goes_dark_when_idle_and_returns_on_a_key(self):
        """The window keeps showing the chosen level meanwhile."""
        self.core.set_keyboard_timeout(30)
        self.tick(14)
        self.assertEqual(self.laptop.number(nodes.KEYBOARD), 1)
        self.tick()
        self.assertEqual(self.laptop.number(nodes.KEYBOARD), 0)
        self.assertEqual(self.core.state()["keyboard"], 1)
        self.core.keyboard.wake()
        self.assertEqual(self.laptop.number(nodes.KEYBOARD), 1)
        self.assertEqual(self._saved().keyboard_timeout, 30)

    def test_choice_made_while_dark_wins(self):
        """Neither a chosen level nor a firmware change is overwritten."""
        self.core.set_keyboard_timeout(30)
        self.tick(16)
        self.core.set_keyboard_backlight(2)
        self.core.keyboard.wake()
        self.assertEqual(self.laptop.number(nodes.KEYBOARD), 2)
        self.tick(16)
        self.laptop.write(nodes.KEYBOARD, 3)
        self.core.keyboard.wake()
        self.assertEqual(self.laptop.number(nodes.KEYBOARD), 3)

    def test_stopping_brings_the_light_back(self):
        """A stopped service must not leave the keyboard dark."""
        self.core.set_keyboard_timeout(30)
        self.tick(16)
        self.core.stop()
        self.assertEqual(self.laptop.number(nodes.KEYBOARD), 1)
        with self.assertRaises(core_module.InvalidRequest):
            self.core.set_keyboard_timeout(31)

    def test_screenpad_brightness_off_and_on(self):
        """The real ScreenPad helpers do the work."""
        self.core.set_screenpad(40)
        self.assertEqual(self.laptop.number(nodes.SCREENPAD), 102)
        self.core.set_screenpad(0)
        self.assertEqual(self.core.state()["screenpad"], 0)
        self.core.set_screenpad(0)
        self.assertEqual(self.laptop.number(nodes.SCREENPAD), 0)
        self.core.set_screenpad(100)
        self.assertEqual(self.laptop.number(nodes.SCREENPAD), 255)
        for percent in (-1, 101):
            with self.assertRaises(core_module.InvalidRequest):
                self.core.set_screenpad(percent)

    def test_missing_controls_are_left_out_of_the_state(self):
        """A model without them shows nothing instead of failing."""
        self.laptop.remove(nodes.SCREENPAD)
        self.assertNotIn("screenpad", self.core.state())
        with self.assertRaises(hardware_module.HardwareError):
            self.core.set_screenpad(50)
        self.laptop.remove("class/backlight/asus_screenpad/max_brightness")
        (self.laptop.sysfs / "class/backlight/asus_screenpad").rmdir()
        self.assertIsNone(self.core.hardware.screenpad_percent())


class TestHardwareAccess(SettingsTestCase):
    """Reads tolerate damage; writes never pretend."""

    def test_unreadable_values_are_absent(self):
        """Malformed text is not a number."""
        self.laptop.write(nodes.TEMPERATURE, "n/a")
        self.assertIsNone(self.core.hardware.temperature())
        self.assertIsNone(hardware_module.read_text(None))

    def test_write_needs_a_control_that_keeps_the_value(self):
        """Missing, rejected and silently ignored writes all fail."""
        with self.assertRaisesRegex(hardware_module.HardwareError, "not available"):
            hardware_module.write_verified(None, 1)
        with self.assertRaisesRegex(hardware_module.HardwareError, "rejected"):
            hardware_module.write_verified(self.laptop.sysfs, 1)
        with self.assertRaisesRegex(hardware_module.HardwareError, "did not keep"):
            hardware_module.write_verified(Path("/dev/null"), 1)

    def test_failing_helpers_are_reported(self):
        """A missing helper or a failing one is an error, not a success."""
        self.assertFalse(hardware_module.run_command(["/nonexistent/helper"]))
        hardware = hardware_module.Hardware(helper_dir="/nonexistent")
        with self.assertRaises(hardware_module.HardwareError):
            hardware.set_screenpad_percent(50)

    def test_laptop_without_any_control(self):
        """Every reading is simply absent."""
        hardware = hardware_module.Hardware(str(self.laptop.root / "empty"))
        self.assertEqual((hardware.fan_modes(), hardware.keyboard_max()), ([], 0))
        readings = (hardware.fan_mode(), hardware.temperature(), hardware.fan_rpm(), hardware.battery_limit())
        self.assertEqual(readings, (None,) * 4)
        hardware.set_automatic_fan()
