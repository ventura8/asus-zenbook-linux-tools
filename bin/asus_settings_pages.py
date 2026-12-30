"""Groups of the main settings page, one class per hardware area."""

from collections.abc import Callable

from asus_i18n import gettext_message, pgettext_message
from asus_settings_gtk import Adw, GLib, Gtk
from asus_settings_reading_rows import ReadingRows
from asus_settings_widgets import ChoiceButtons, DropDownRow, SwitchRow, choice_row, level_name

Change = Callable[[str, GLib.Variant], None]

MODE_ICONS = {
    "quiet": "power-profile-power-saver-symbolic",
    "balanced": "power-profile-balanced-symbolic",
    "performance": "power-profile-performance-symbolic",
    "full": "weather-windy-symbolic",
}
SLIDER_DELAY_MS = 150


def _off() -> str:
    return pgettext_message("ScreenPad backlight state", "Off")


class CoolingGroup(Adw.PreferencesGroup):
    """Live readings, fixed modes and the custom curve switch."""

    __gtype_name__ = "AsusCoolingGroup"

    def __init__(self, change: Change, open_curve: Callable[[], None]) -> None:
        super().__init__(title=gettext_message("Cooling"))
        self._change = change
        self._curve: dict[str, int] = {}
        self._temperature = self._reading()
        self._speed = self._reading()
        self._details = ReadingRows()
        self.modes = ChoiceButtons(self._on_mode)
        self.curve_row = SwitchRow(
            gettext_message("Custom curve"),
            gettext_message("Choose the cooling by processor temperature"),
            self._on_curve,
        )
        edit = Gtk.Button(icon_name="document-edit-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"])
        edit.set_tooltip_text(gettext_message("Edit curve"))
        edit.connect("clicked", lambda _button: open_curve())
        self.curve_row.add_suffix(edit)
        self._add_rows()

    def _add_rows(self) -> None:
        readings = Gtk.Box(homogeneous=True)
        readings.append(self._labelled(self._temperature, gettext_message("Processor temperature")))
        readings.append(self._labelled(self._speed, gettext_message("Fan speed")))
        self._add_padded(readings, 18)
        self._details.add_to(self)
        self._add_padded(self.modes, 12)
        self.add(self.curve_row)

    def _add_padded(self, child: Gtk.Widget, vertical: int) -> None:
        box = Gtk.Box(margin_top=vertical, margin_bottom=vertical, margin_start=12, margin_end=12)
        child.set_hexpand(True)
        box.append(child)
        self.add(Adw.PreferencesRow(child=box, activatable=False, focusable=False))

    @staticmethod
    def _reading() -> Gtk.Label:
        return Gtk.Label(css_classes=["title-1", "numeric"])

    @staticmethod
    def _labelled(value: Gtk.Label, name: str) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        box.append(value)
        box.append(Gtk.Label(label=name, wrap=True, css_classes=["caption", "dimmed", "dim-label"]))
        return box

    def show_state(self, state: dict) -> None:
        """Display the current cooling state."""
        available = state["fan_modes"]
        self.set_visible(bool(available))
        for mode in [mode for mode in available if mode not in self.modes.values]:
            self.modes.add(mode, level_name(mode), MODE_ICONS[mode])
        self._show_readings(state.get("temperature"), state.get("fan_rpm"))
        self._details.show_state(state)
        self._curve = state["curve"]
        self.modes.select(None if state["curve_enabled"] else state.get("fan_mode"))
        self.curve_row.show_active(state["curve_enabled"])

    def _show_readings(self, temperature: float | None, speed: int | None) -> None:
        self._temperature.set_label("–" if temperature is None else f"{temperature:.0f} °C")
        self._speed.set_label("–" if speed is None else f"{speed} RPM")

    def _on_mode(self, mode: object) -> None:
        self._change("SetFanMode", GLib.Variant("(s)", (mode,)))

    def _on_curve(self, enabled: bool) -> None:
        self.send_curve(enabled, self._curve)

    def send_curve(self, enabled: bool, curve: dict[str, int]) -> None:
        """Save a curve and choose whether the fan follows it."""
        self._curve = curve
        self._change("SetFanCurve", GLib.Variant("(ba{si})", (enabled, curve)))


class BatteryGroup(Adw.PreferencesGroup):
    """Charge limit, one full charge and battery health."""

    __gtype_name__ = "AsusBatteryGroup"

    def __init__(self, change: Change) -> None:
        super().__init__(title=gettext_message("Battery"))
        self.limits = ChoiceButtons(lambda limit: change("SetBatteryLimit", GLib.Variant("(i)", (limit,))))
        for limit in (60, 80, 100):
            self.limits.add(limit, f"{limit}%")
        self.once = SwitchRow(
            gettext_message("Fully charge once"),
            gettext_message("Returns to the limit when full or after 24 hours."),
            lambda enabled: change("SetFullCharge", GLib.Variant("(b)", (enabled,))),
        )
        self.health = Adw.ActionRow(title=gettext_message("Battery health"))
        self._health = Gtk.Label(css_classes=["dim-label", "numeric"])
        self.health.add_suffix(self._health)
        self.add(
            choice_row(
                gettext_message("Charge limit"),
                gettext_message("A lower limit keeps the battery healthy for longer."),
                self.limits,
            )
        )
        self.add(self.once)
        self.add(self.health)

    def show_state(self, state: dict) -> None:
        """Display the current battery state."""
        limit = state.get("battery_limit")
        self.set_visible(limit is not None)
        self.limits.select(limit)
        self.once.show_active(state["full_charge"])
        self.once.set_sensitive(state["full_charge"] or limit != 100)
        self._show_health(state.get("battery_health"), state.get("battery_cycles"))

    def _show_health(self, health: int | None, cycles: int | None) -> None:
        self.health.set_visible(health is not None)
        self._health.set_label(f"{health}%")
        self.health.set_subtitle(gettext_message("Charge cycles: %d") % cycles if cycles else "")


class KeyboardGroup(Adw.PreferencesGroup):
    """Keyboard backlight level and idle time."""

    __gtype_name__ = "AsusKeyboardGroup"

    def __init__(self, change: Change) -> None:
        super().__init__(title=gettext_message("Keyboard"))
        self.levels = ChoiceButtons(lambda level: change("SetKeyboardBacklight", GLib.Variant("(i)", (level,))))
        self.idle = DropDownRow(
            gettext_message("Turn off when not typing"),
            (
                (0, gettext_message("Never")),
                (30, gettext_message("After 30 seconds")),
                (60, gettext_message("After 1 minute")),
                (300, gettext_message("After 5 minutes")),
            ),
            lambda seconds: change("SetKeyboardTimeout", GLib.Variant("(i)", (seconds,))),
        )
        self.add(choice_row(gettext_message("Backlight"), "", self.levels))
        self.add(self.idle)

    @staticmethod
    def _labels(maximum: int) -> list[str]:
        if maximum == 3:
            return [_off(), gettext_message("Low"), gettext_message("Medium"), gettext_message("High")]
        return [_off(), *(str(level) for level in range(1, maximum + 1))]

    def show_state(self, state: dict) -> None:
        """Display the current keyboard state."""
        maximum = state["keyboard_max"]
        self.set_visible(maximum > 0)
        if not self.levels.values:
            for level, label in enumerate(self._labels(maximum)):
                self.levels.add(level, label)
        self.levels.select(state.get("keyboard"))
        self.idle.show_value(state["keyboard_timeout"])


class ScreenpadGroup(Adw.PreferencesGroup):
    """ScreenPad power and brightness."""

    __gtype_name__ = "AsusScreenpadGroup"

    def __init__(self, change: Change) -> None:
        super().__init__(title="ScreenPad")
        self._change = change
        self._timer = 0
        self._last_level = 100
        self.power = SwitchRow(gettext_message("ScreenPad backlight"), "", self._on_power)
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, 100, 1)
        self.scale.set_size_request(220, -1)
        self.scale.update_property([Gtk.AccessibleProperty.LABEL], [gettext_message("ScreenPad brightness")])
        self.scale.connect("change-value", self._on_slide)
        self.brightness = Adw.ActionRow(title=gettext_message("ScreenPad brightness"))
        self.brightness.add_suffix(self.scale)
        self.add(self.power)
        self.add(self.brightness)

    def show_state(self, state: dict) -> None:
        """Display the current ScreenPad state."""
        level = state.get("screenpad")
        self.set_visible(level is not None)
        if level is None or self._timer:
            return
        self.power.show_active(level > 0)
        self.brightness.set_sensitive(level > 0)
        if level > 0:
            self._last_level = level
        self.scale.set_value(self._last_level)

    def _send(self, percent: int) -> None:
        self._change("SetScreenpad", GLib.Variant("(i)", (percent,)))

    def _on_power(self, enabled: bool) -> None:
        self._send(self._last_level if enabled else 0)

    def _on_slide(self, _scale: Gtk.Scale, _scroll: object, value: float) -> bool:
        self._last_level = min(100, max(1, round(value)))
        if not self._timer:
            self._timer = GLib.timeout_add(SLIDER_DELAY_MS, self._apply_slide)
        return False

    def _apply_slide(self) -> bool:
        self._timer = 0
        self._send(self._last_level)
        return GLib.SOURCE_REMOVE
