"""The settings window from mouse click to hardware node.

Real GTK on a virtual display talks over a real message bus to the real
service, which writes a temporary sysfs tree.
"""

import atexit
import importlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.shared import fake_laptop as nodes
from tests.shared.fake_acpi import FakeFirmware
from tests.shared.fake_laptop import FakeLaptop
from tests.shared.gtk_display import Screen, missing_tools, pointer, start_display
from tests.shared.private_bus import BUS_NAME, PrivateBus, stop_process

_BIN_DIR = Path(__file__).resolve().parents[4] / "bin"
if str(_BIN_DIR) not in sys.path:
    sys.path.insert(0, str(_BIN_DIR))

_MISSING = missing_tools()
SHARED = {}


@unittest.skipIf(_MISSING, f"not installed: {', '.join(_MISSING)}")
class SettingsWindowTestCase(unittest.TestCase):
    """One display and bus for all windows; a new laptop and service per test."""

    @classmethod
    def setUpClass(cls):
        """Open the display before GTK loads; it cannot change afterwards."""
        if "display" not in SHARED:
            SHARED["display"] = start_display()
            # GTK ends the process when its display goes away, so later test modules need it too.
            atexit.register(stop_process, SHARED["display"])
            directory = tempfile.mkdtemp()
            unittest.addModuleCleanup(shutil.rmtree, directory)
            bus = PrivateBus(directory)
            unittest.addModuleCleanup(bus.close)
            os.environ.update(bus.environment)
            SHARED["bus"] = bus
            SHARED["app"] = importlib.import_module("asus_settings_app")
            gio = importlib.import_module("asus_settings_gtk").Gio
            # Keep both: Gio replaces a released connection with one that ends the process on close.
            SHARED["connections"] = [gio.bus_get_sync(kind, None) for kind in (gio.BusType.SYSTEM, gio.BusType.SESSION)]
            for connection in SHARED["connections"]:
                connection.set_exit_on_close(False)
            # One application per process, as in real use; each test opens a window.
            client = importlib.import_module("asus_settings_client").SettingsClient()
            SHARED["application"] = SHARED["app"].SettingsApp(client)
            SHARED["application"].register(None)
        cls.bus = SHARED["bus"]
        cls.app_module = SHARED["app"]
        cls.gtk = importlib.import_module("asus_settings_gtk")

    def setUp(self):
        """Start the service for a new laptop."""
        self.laptop = FakeLaptop(self)
        self.bus.allow("yes")
        self.service = None

    def _start_service(self):
        """Run the service until the test ends."""
        self.service = self.bus.start_service(self.laptop)
        self.addCleanup(self.bus.wait_for_name, BUS_NAME, False)
        self.addCleanup(stop_process, self.service)

    def open_window(self, page="settings"):
        """Launch the application and wait for one of its pages."""
        application = SHARED["application"]
        application.activate()
        window = application.get_active_window()
        window.set_default_size(620, 1650)
        screen = Screen(self.gtk.Gtk, self.gtk.GLib, window)
        self.addCleanup(self._close, application, screen)
        screen.wait(lambda: window.stack.get_visible_child_name() == page, f"the {page} page")
        screen.spin(0.4)
        return screen

    @staticmethod
    def _close(application, screen):
        for window in application.get_windows():
            window.close()
        screen.wait(lambda: not application.get_windows(), "the window to close")

    def choose(self, screen, text, within=None):
        """Click a linked button by its text, inside a row or anywhere."""
        gtk = self.gtk.Gtk
        if within is None:
            screen.click(screen.with_text(gtk.ToggleButton, text))
            return
        row = screen.with_text(self.gtk.Adw.ActionRow, within)
        for button in screen.widgets(gtk.ToggleButton, row):
            if button.get_label() == text:
                screen.click(button)
                return
        self.fail(f"{within} offers no {text}")

    def switch_of(self, screen, title):
        """The switch at the end of a row."""
        row = screen.with_text(self.gtk.Adw.ActionRow, title)
        return screen.widgets(self.gtk.Gtk.Switch, row)[0]

    def scale_of(self, screen, title):
        """The slider at the end of a row."""
        row = screen.with_text(self.gtk.Adw.ActionRow, title)
        return screen.widgets(self.gtk.Gtk.Scale, row)[0]

    @staticmethod
    def toggle(screen, switch):
        """Click a switch and let its animation end, which is when it changes."""
        screen.click(switch)
        screen.spin(0.25)

    def expect(self, screen, node, value):
        """Wait until a hardware node has a value."""
        screen.wait(lambda: self.laptop.number(node) == value, f"{node} = {value}, now {self.laptop.read(node)}")

    def _saved(self):
        """What the service has stored."""
        return json.loads((self.laptop.state / "settings.json").read_text(encoding="utf-8"))


class TestFanPercentage(SettingsWindowTestCase):
    """The fixed fan speed, which only some laptops accept."""

    def test_switch_and_slider(self):
        """The slider appears with the switch, and a mode ends both."""
        firmware = FakeFirmware(self, self.laptop)
        self._start_service()
        screen = self.open_window()
        fixed = self.switch_of(screen, "Fixed fan speed")
        self.toggle(screen, fixed)
        screen.wait(lambda: firmware.duty == 153, "60%")
        screen.spin(0.5)
        scale = next(scale for scale in screen.widgets(self.gtk.Gtk.Scale) if scale.get_draw_value())
        screen.wait(scale.is_visible, "the slider")
        screen.drag(screen.point(scale, 0.6), screen.point(scale, 0.9))
        screen.wait(lambda: firmware.duty > 190, "a faster fan")
        balanced = screen.with_text(self.gtk.Gtk.ToggleButton, "Balanced")
        self.assertFalse(balanced.get_active())
        self.choose(screen, "Balanced")
        screen.wait(lambda: balanced.get_active() and not fixed.get_active(), "the switch to go off")

    def test_absent_without_a_control(self):
        """Whole fan modes only: the row is hidden."""
        self._start_service()
        screen = self.open_window()
        self.assertNotIn("Fixed fan speed", screen.texts())


class TestMainPage(SettingsWindowTestCase):
    """Every control of the main page."""

    def setUp(self):
        """Open the window on a complete laptop."""
        super().setUp()
        self._start_service()
        self.screen = self.open_window()

    def test_readings_are_live(self):
        """Temperature, fan speed and battery health come from the laptop."""
        texts = self.screen.texts()
        for expected in ("50 °C", "2400 RPM", "96%", "Charge cycles: 137"):
            self.assertIn(expected, texts)
        self.laptop.set_temperature(61)
        self.laptop.write("class/hwmon/hwmon7/fan1_input", 3100)
        self.screen.wait(lambda: {"61 °C", "3100 RPM"} <= set(self.screen.texts()), "new readings")

    def test_processor_details(self):
        """Name, clock and memory appear once the laptop reports them."""
        self.laptop.add_processor()
        self.screen.wait(lambda: "11th Gen Intel Core i9-11900H" in self.screen.texts(), "the processor")
        row = self.screen.with_text(self.gtk.Adw.ActionRow, "11th Gen Intel Core i9-11900H")
        self.assertIn("3000 MHz", row.get_subtitle())
        self.assertIn("Memory: 11.5 / 31 GB", row.get_subtitle())

    def test_graphics_cards_below_the_processor(self):
        """Rows appear with live readings, and a sleeping card says so."""
        self.assertNotIn("Intel UHD Graphics", self.screen.texts())
        self.laptop.add_graphics_cards()
        self.screen.wait(lambda: "55 °C" in self.screen.texts(), "the graphics cards")
        row = self.gtk.Adw.ActionRow
        nvidia = self.screen.with_text(row, "NVIDIA GeForce RTX 3080")
        self.assertEqual(nvidia.get_subtitle(), "Load: 7% · 210 MHz · 14.7 W · Memory: 0.5 / 8 GB")
        intel = self.screen.with_text(row, "Intel UHD Graphics")
        self.assertIn("Uses the processor's temperature sensor", intel.get_subtitle())
        heights = [self.screen.point(widget)[1] for widget in (intel, nvidia)]
        processor = self.screen.with_text(self.gtk.Adw.PreferencesRow, "Processor temperature")
        self.assertEqual([self.screen.point(processor)[1], *heights], sorted([self.screen.point(processor)[1], *heights]))
        self.laptop.sleep_nvidia()
        self.screen.wait(lambda: nvidia.get_subtitle() == "Turned off to save power", "the card to sleep")
        self.assertIn("–", self.screen.texts())

    def test_every_fan_mode(self):
        """Each button changes the firmware and stays selected."""
        for text, node, value in (
            ("Quiet", nodes.FAN_PROFILE, 2),
            ("Performance", nodes.FAN_PROFILE, 1),
            ("Full speed", nodes.FAN_OVERRIDE, 0),
            ("Balanced", nodes.FAN_PROFILE, 0),
        ):
            self.choose(self.screen, text)
            self.expect(self.screen, node, value)
            self.assertTrue(self.screen.with_text(self.gtk.Gtk.ToggleButton, text).get_active())
        self.expect(self.screen, nodes.FAN_OVERRIDE, 2)

    def test_clicking_the_active_mode_keeps_it(self):
        """A linked group never ends with nothing selected."""
        self.choose(self.screen, "Balanced")
        self.assertTrue(self.screen.with_text(self.gtk.Gtk.ToggleButton, "Balanced").get_active())
        self.assertFalse(self.laptop.profile_log.exists())

    def test_custom_curve_switch(self):
        """The curve replaces the fixed modes, and a fixed mode ends the curve."""
        curve = self.switch_of(self.screen, "Custom curve")
        self.toggle(self.screen, curve)
        self.expect(self.screen, nodes.FAN_PROFILE, 2)
        balanced = self.screen.with_text(self.gtk.Gtk.ToggleButton, "Balanced")
        self.screen.wait(lambda: curve.get_active() and not balanced.get_active(), "the curve to take over")
        self.assertTrue(self._saved()["curve_enabled"])
        self.choose(self.screen, "Performance")
        self.expect(self.screen, nodes.FAN_PROFILE, 1)
        self.screen.wait(lambda: not curve.get_active(), "the switch to go off")

    def test_battery_limit_and_full_charge(self):
        """Limits, and one full charge that can be cancelled."""
        for text in ("60%", "80%"):
            self.choose(self.screen, text)
            self.expect(self.screen, nodes.BATTERY_LIMIT, int(text[:-1]))
        once = self.switch_of(self.screen, "Fully charge once")
        self.toggle(self.screen, once)
        self.expect(self.screen, nodes.BATTERY_LIMIT, 100)
        self.assertTrue(self.screen.with_text(self.gtk.Gtk.ToggleButton, "80%").get_active())
        self.toggle(self.screen, once)
        self.expect(self.screen, nodes.BATTERY_LIMIT, 80)
        self.choose(self.screen, "100%")
        self.expect(self.screen, nodes.BATTERY_LIMIT, 100)
        self.screen.wait(lambda: not once.is_sensitive(), "the full charge switch to be disabled")

    def test_keyboard_backlight_levels(self):
        """All four levels, by name."""
        for text, level in (("Off", 0), ("High", 3), ("Medium", 2), ("Low", 1)):
            self.choose(self.screen, text, within="Backlight")
            self.expect(self.screen, nodes.KEYBOARD, level)

    def test_keyboard_idle_time(self):
        """The choice is made in the list that opens from the row."""
        row = self.screen.with_text(self.gtk.Adw.ComboRow, "Turn off when not typing")
        self.screen.click(row)
        self.screen.wait(lambda: "After 1 minute" in self.screen.texts(), "the list to open")
        self.screen.spin(0.3)
        pointer("key", "Down", "Down", "Return")
        self.screen.wait(lambda: row.get_selected() == 2, "the choice")
        self.screen.wait(lambda: self._saved_timeout() == 60, "the saved idle time")

    def _saved_timeout(self):
        path = self.laptop.state / "settings.json"
        return self._saved()["keyboard_timeout"] if path.exists() else None

    def test_screenpad_slider_and_switch(self):
        """Dragging dims the panel; off and on return to the same level."""
        scale = self.scale_of(self.screen, "ScreenPad brightness")
        power = self.switch_of(self.screen, "ScreenPad backlight")
        self.screen.drag(self.screen.point(scale, 0.5), self.screen.point(scale, 0.25))
        self.screen.wait(lambda: self.laptop.number(nodes.SCREENPAD) < 90, "a dimmer ScreenPad")
        self.screen.spin(0.5)
        level = self.laptop.number(nodes.SCREENPAD)
        self.toggle(self.screen, power)
        self.expect(self.screen, nodes.SCREENPAD, 0)
        self.screen.wait(lambda: not scale.is_sensitive(), "the slider to be disabled")
        self.toggle(self.screen, power)
        self.screen.wait(lambda: abs(self.laptop.number(nodes.SCREENPAD) - level) <= 2, f"level {level} again")

    def _click_system_settings(self, helper):
        """Click the link with a stand-in for the desktop's settings launcher."""
        if helper is not None:
            path = self.laptop.root / "asus-control-center.sh"
            path.write_text(helper, encoding="utf-8")
            path.chmod(0o755)
        with patch.object(self.app_module, "__file__", str(self.laptop.root / "asus_settings_app.py")):
            self.screen.click(self.screen.with_text(self.gtk.Adw.ActionRow, "System Settings"))

    def test_system_settings_link(self):
        """The link opens the desktop's own settings, not this window again."""
        called = self.laptop.root / "called"
        self._click_system_settings(f'#!/bin/sh\necho "$@" > "{called}"\n')
        self.screen.wait(lambda: called.exists() and called.stat().st_size, "the helper to run")
        self.assertEqual(called.read_text(encoding="utf-8").strip(), "--system-settings")

    def _expect_system_settings_message(self, helper):
        self._click_system_settings(helper)
        self.screen.wait(lambda: "System Settings could not be opened." in self.screen.texts(), "the message")

    def test_missing_system_settings_helper_is_explained(self):
        """The launcher is not installed."""
        self._expect_system_settings_message(None)

    def test_failing_system_settings_helper_is_explained(self):
        """The launcher runs but opens nothing."""
        self._expect_system_settings_message("#!/bin/sh\nexit 1\n")

    def test_refresh_does_not_swallow_a_click(self):
        """State arriving during the switch animation leaves the click alone."""
        power = self.switch_of(self.screen, "ScreenPad backlight")
        (state,) = self.bus.call("GetState")
        self.screen.click(power)
        self.screen.window.show_state(state)
        self.expect(self.screen, nodes.SCREENPAD, 0)

    def test_refused_change_is_explained_and_undone(self):
        """Without permission the window returns to the real state."""
        self.bus.allow("no")
        self.choose(self.screen, "Performance")
        self.screen.wait(lambda: "The change could not be applied." in self.screen.texts(), "the message")
        balanced = self.screen.with_text(self.gtk.Gtk.ToggleButton, "Balanced")
        self.screen.wait(balanced.get_active, "the old mode to be shown")
        self.assertEqual(self.laptop.number(nodes.FAN_PROFILE), 0)


class TestServiceStart(SettingsWindowTestCase):
    """Opening the window is enough to get a stopped service running."""

    def setUp(self):
        """Offer the service on the bus without starting it."""
        super().setUp()
        self.bus.offer_service(self.laptop)
        self.addCleanup(self.bus.withdraw_service)

    @staticmethod
    def _wait_for_page(screen, page):
        screen.wait(lambda: screen.window.stack.get_visible_child_name() == page, f"the {page} page")

    def test_opening_the_window_starts_the_service(self):
        """The service did not start at boot; the settings work all the same."""
        self.assertFalse(self.bus.has_name(BUS_NAME))
        screen = self.open_window()
        self.choose(screen, "Performance")
        self.expect(screen, nodes.FAN_PROFILE, 1)

    def test_a_service_stopped_on_purpose_stays_stopped_until_asked(self):
        """The open window only watches; pressing the key again starts it."""
        screen = self.open_window()
        self.bus.stop_started_service()
        self._wait_for_page(screen, "unavailable")
        screen.spin(self.app_module.REFRESH_SECONDS + 1)
        self.assertFalse(self.bus.has_name(BUS_NAME))
        SHARED["application"].activate()
        self._wait_for_page(screen, "settings")
        self.assertTrue(self.bus.has_name(BUS_NAME))

    def test_a_change_starts_the_service(self):
        """A choice made just after the service stopped is still applied."""
        screen = self.open_window()
        self.bus.stop_started_service()
        screen.window.change("SetFanMode", self.gtk.GLib.Variant("(s)", ("performance",)))
        self.expect(screen, nodes.FAN_PROFILE, 1)

    def test_a_service_that_cannot_start_is_explained(self):
        """The window does not wait forever, and asking twice is harmless."""
        self.bus.offer_broken_service()
        screen = self.open_window("unavailable")
        self.assertIn("The ASUS settings service is not running.", screen.texts())
        SHARED["application"].activate()
        SHARED["application"].activate()
        self.assertEqual(screen.window.stack.get_visible_child_name(), "loading")
        self._wait_for_page(screen, "unavailable")

    def test_every_choice_survives_a_restart(self):
        """What the user chose is applied and shown again after a reboot."""
        screen = self.open_window()
        self.choose(screen, "60%")
        self.expect(screen, nodes.BATTERY_LIMIT, 60)
        self.choose(screen, "High", within="Backlight")
        self.expect(screen, nodes.KEYBOARD, 3)
        self.toggle(screen, self.switch_of(screen, "Custom curve"))
        self.expect(screen, nodes.FAN_PROFILE, 2)
        self._close(SHARED["application"], screen)
        self.bus.stop_started_service()
        self.laptop.write(nodes.BATTERY_LIMIT, 100)
        self.laptop.write(nodes.FAN_PROFILE, 0)
        screen = self.open_window()
        self.expect(screen, nodes.BATTERY_LIMIT, 60)
        self.expect(screen, nodes.FAN_PROFILE, 2)
        toggles = self.gtk.Gtk.ToggleButton
        for text in ("60%", "High"):
            self.assertTrue(screen.with_text(toggles, text).get_active(), text)
        self.assertTrue(self.switch_of(screen, "Custom curve").get_active())


class TestCurveEditor(SettingsWindowTestCase):
    """The curve page: graph, rows, reset and saving."""

    def setUp(self):
        """Open the editor through its button."""
        super().setUp()
        self._start_service()
        self.screen = self.open_window()
        row = self.screen.with_text(self.gtk.Adw.ActionRow, "Custom curve")
        self.screen.click(self.screen.widgets(self.gtk.Gtk.Button, row)[0])
        self.screen.wait(lambda: "Reset" in self.screen.texts(), "the editor")
        self.screen.spin(0.5)
        self.view = self.screen.window.curve.view

    def _saved_curve(self):
        path = self.laptop.state / "settings.json"
        return self._saved()["curve"] if path.exists() else None

    def _handle(self, level, temperature):
        left = self.view.x_for(temperature) / self.view.get_width()
        return self.screen.point(self.view, left, self.view.y_for(level) / self.view.get_height())

    def test_dragging_a_step_moves_and_saves_it(self):
        """A handle follows the pointer; the graph elsewhere does not."""
        self.screen.drag(self._handle("balanced", 60), self._handle("balanced", 70))
        self.screen.wait(lambda: self._saved_curve() is not None, "the edit to be saved")
        self.assertEqual(self._saved_curve(), {"quiet": 0, "balanced": 70, "full": 85})
        self.screen.drag(self._handle("quiet", 35), self._handle("quiet", 60))
        self.screen.spin(0.6)
        self.assertEqual(self._saved_curve(), {"quiet": 0, "balanced": 70, "full": 85})
        self.assertFalse(self._saved()["curve_enabled"])

    def test_rows_enable_and_change_steps(self):
        """Switches and number fields edit the same curve."""
        self.toggle(self.screen, self.switch_of(self.screen, "Performance"))
        self.screen.wait(lambda: "performance" in (self._saved_curve() or {}), "the added step")
        row = self.screen.with_text(self.gtk.Adw.ActionRow, "Performance")
        spin = self.screen.widgets(self.gtk.Gtk.SpinButton, row)[0]
        more = self.screen.widgets(self.gtk.Gtk.Button, spin)[-1]
        before = self._saved()["curve"]["performance"]
        self.screen.click(more)
        self.screen.wait(lambda: self._saved_curve()["performance"] == before + 1, "one degree more")
        self.toggle(self.screen, self.switch_of(self.screen, "Quiet"))
        self.screen.wait(lambda: "quiet" not in self._saved_curve(), "the removed step")
        self.assertEqual(self._saved_curve()["balanced"], 0)

    def test_running_curve_follows_edits_and_reset(self):
        """An edit applies at once; Reset returns to the default."""
        self.bus.call("SetFanCurve", "(ba{si})", True, {"quiet": 0, "full": 90})
        self.screen.wait(lambda: self.screen.window.curve.model.enabled == ["quiet", "full"], "the new curve")
        self.screen.wait(self.screen.window.groups[0].curve_row.switch.get_active, "the running curve")
        self.screen.click(self.screen.with_text(self.gtk.Gtk.Button, "Reset"))
        self.screen.wait(lambda: self._saved_curve() == {"quiet": 0, "balanced": 60, "full": 85}, "the default")
        self.assertTrue(self._saved()["curve_enabled"])

    def test_closing_at_once_keeps_the_edit(self):
        """The window waits for the service before it goes away."""
        self.toggle(self.screen, self.switch_of(self.screen, "Balanced"))
        self.screen.wait(lambda: self.screen.window.curve.editing, "the edit")
        self.assertIsNone(self._saved_curve())
        self.screen.window.close()
        self.screen.wait(lambda: self._saved_curve() == {"quiet": 0, "full": 85}, "the edit to be saved")

    def test_accent_fallback_for_older_libadwaita(self):
        """Libadwaita before 1.6 has no accent colour to follow."""
        view = importlib.import_module("asus_settings_curve_view")

        with patch.object(view.Adw.StyleManager, "get_default", return_value=object()):
            self.view.queue_draw()
            self.screen.spin(0.1)


class TestOtherLaptops(SettingsWindowTestCase):
    """Missing hardware, a missing service and a service that returns."""

    def test_only_available_controls_are_shown(self):
        """A model with nothing but a two-level keyboard light."""
        for name in (nodes.FAN_OVERRIDE, nodes.FAN_PROFILE, nodes.BATTERY_LIMIT, nodes.TEMPERATURE):
            self.laptop.remove(name)
        self.laptop.remove(nodes.SCREENPAD)
        self.laptop.write("class/leds/asus::kbd_backlight/max_brightness", 2)
        self._start_service()
        screen = self.open_window()
        texts = screen.texts()
        for absent in ("Cooling", "Battery", "ScreenPad"):
            self.assertNotIn(absent, texts)
        self.choose(screen, "2", within="Backlight")
        self.expect(screen, nodes.KEYBOARD, 2)

    def test_missing_readings_are_dashes(self):
        """Modes still work without a sensor or a fan counter."""
        self.laptop.remove(nodes.TEMPERATURE)
        self.laptop.remove("class/hwmon/hwmon7/fan1_input")
        self._start_service()
        self.assertEqual(self.open_window().texts().count("–"), 2)

    def test_service_away_and_back(self):
        """The window explains the problem and recovers by itself."""
        screen = self.open_window("unavailable")
        self.assertIn("Settings are unavailable", screen.texts())
        self._start_service()
        screen.wait(lambda: screen.window.stack.get_visible_child_name() == "settings", "the service to be noticed")
        stop_process(self.service)
        screen.wait(lambda: screen.window.stack.get_visible_child_name() == "unavailable", "the loss to be noticed")

    def test_no_message_bus(self):
        """Without any bus the client reports the service as away."""
        client = importlib.import_module("asus_settings_client")
        error = self.gtk.GLib.Error("no bus")
        answers = []
        with patch.object(client.Gio, "bus_get_sync", side_effect=error):
            client.SettingsClient().fetch(answers.append)
        self.assertEqual(answers, [None])

    def test_second_launch_reuses_the_window(self):
        """Pressing the key again brings the same window forward."""
        self._start_service()
        screen = self.open_window()
        application = screen.window.get_application()
        application.activate()
        self.assertEqual(len(application.get_windows()), 1)

    def test_entry_point(self):
        """``--check`` loads the libraries; a normal start runs the application."""
        with patch.object(sys, "argv", ["asus_settings_app.py", "--check"]):
            self.assertEqual(self.app_module.main(), 0)
        with (
            patch.object(sys, "argv", ["asus_settings_app.py"]),
            patch.object(self.app_module.Adw.Application, "run", return_value=0) as run,
        ):
            self.assertEqual(self.app_module.main(), 0)
        run.assert_called_once_with(["asus_settings_app.py"])
