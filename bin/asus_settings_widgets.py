"""Small building blocks shared by the settings pages."""

from collections.abc import Callable, Sequence

from asus_i18n import gettext_message
from asus_settings_gtk import Adw, GLib, Gtk

SLIDER_DELAY_MS = 150


def level_name(level: str) -> str:
    """Translated name of a cooling level."""
    names = {
        "quiet": gettext_message("Quiet"),
        "balanced": gettext_message("Balanced"),
        "performance": gettext_message("Performance"),
        "full": gettext_message("Full speed"),
    }
    return names[level]


class ChoiceButtons(Gtk.Box):
    """Linked buttons where at most one is active."""

    __gtype_name__ = "AsusChoiceButtons"

    def __init__(self, on_chosen: Callable[[object], None]) -> None:
        super().__init__(homogeneous=True, valign=Gtk.Align.CENTER, css_classes=["linked"])
        self._on_chosen = on_chosen
        self._buttons: dict[object, Gtk.ToggleButton] = {}
        self._updating = False

    @property
    def values(self) -> list[object]:
        """Offered values, in order."""
        return list(self._buttons)

    def add(self, value: object, label: str, icon: str | None = None) -> None:
        """Append one choice, with an optional icon above its label."""
        button = Gtk.ToggleButton()
        if icon is None:
            button.set_label(label)
        else:
            button.set_child(self._icon_label(label, icon))
            button.update_property([Gtk.AccessibleProperty.LABEL], [label])
        button.connect("toggled", self._on_toggled, value)
        self._buttons[value] = button
        self.append(button)

    @staticmethod
    def _icon_label(label: str, icon: str) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=10, margin_bottom=10)
        box.append(Gtk.Image(icon_name=icon, pixel_size=20))
        box.append(Gtk.Label(label=label, wrap=True, justify=Gtk.Justification.CENTER, css_classes=["caption-heading"]))
        return box

    def select(self, value: object) -> None:
        """Show the current value without reporting it as a choice."""
        self._updating = True
        for choice, button in self._buttons.items():
            button.set_active(choice == value)
        self._updating = False

    def _on_toggled(self, button: Gtk.ToggleButton, value: object) -> None:
        if self._updating:
            return
        chosen = button.get_active()
        # Clicking the active choice must not leave nothing selected.
        self.select(value)
        if chosen:
            self._on_chosen(value)


def choice_row(title: str, subtitle: str, buttons: ChoiceButtons) -> Adw.ActionRow:
    """A row with linked buttons at its end."""
    row = Adw.ActionRow(title=title, subtitle=subtitle)
    row.add_suffix(buttons)
    return row


def show_switch(switch: Gtk.Switch, active: bool) -> None:
    """Set a switch only when it differs.

    GTK applies a click when its short animation ends, and setting the switch
    meanwhile, even to the value it has, would cancel that click.
    """
    if switch.get_active() != active:
        switch.set_active(active)


class SwitchRow(Adw.ActionRow):
    """A switch row that reports only changes made by the user."""

    __gtype_name__ = "AsusSwitchRow"

    def __init__(self, title: str, subtitle: str, on_switched: Callable[[bool], None]) -> None:
        super().__init__(title=title, subtitle=subtitle)
        self._on_switched = on_switched
        self._updating = False
        self.switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.switch.connect("notify::active", self._on_notify)
        self.add_suffix(self.switch)
        self.set_activatable_widget(self.switch)

    def show_active(self, active: bool) -> None:
        """Display the current value."""
        self._updating = True
        show_switch(self.switch, active)
        self._updating = False

    def _on_notify(self, *_change: object) -> None:
        if not self._updating:
            self._on_switched(self.switch.get_active())


class SliderRow(Adw.ActionRow):
    """A slider that reports a pause in the movement, not every step of it."""

    __gtype_name__ = "AsusSliderRow"

    def __init__(self, title: str, lowest: int, on_chosen: Callable[[int], None]) -> None:
        super().__init__(title=title)
        self._on_chosen = on_chosen
        self._range = (lowest, 100)
        self._timer = 0
        self.value = 100
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lowest, 100, 1)
        self.scale.set_size_request(220, -1)
        self.scale.update_property([Gtk.AccessibleProperty.LABEL], [title])
        self.scale.connect("change-value", self._on_slide)
        self.add_suffix(self.scale)

    @property
    def moving(self) -> bool:
        """Whether a movement has not been reported yet."""
        return bool(self._timer)

    def show_percentage(self) -> None:
        """Print the value beside the slider."""
        self.scale.set_draw_value(True)
        self.scale.set_value_pos(Gtk.PositionType.LEFT)
        self.scale.set_format_value_func(lambda _scale, value: f"{value:.0f}%")

    def show_value(self, value: int) -> None:
        """Display the current value, unless the user is changing it."""
        if not self._timer:
            self.value = value
            self.scale.set_value(value)

    def _on_slide(self, _scale: Gtk.Scale, _scroll: object, value: float) -> bool:
        lowest, highest = self._range
        self.value = min(highest, max(lowest, round(value)))
        if not self._timer:
            self._timer = GLib.timeout_add(SLIDER_DELAY_MS, self._apply)
        return False

    def _apply(self) -> bool:
        self._timer = 0
        self._on_chosen(self.value)
        return GLib.SOURCE_REMOVE


class DropDownRow(Adw.ComboRow):
    """A drop-down of fixed values that reports only user changes."""

    __gtype_name__ = "AsusDropDownRow"

    def __init__(self, title: str, choices: Sequence[tuple[int, str]], on_chosen: Callable[[int], None]) -> None:
        super().__init__(title=title, model=Gtk.StringList.new([label for _value, label in choices]))
        self._values = [value for value, _label in choices]
        self._on_chosen = on_chosen
        self._updating = False
        self.connect("notify::selected", self._on_notify)

    def show_value(self, value: int) -> None:
        """Display the current value."""
        self._updating = True
        if value in self._values:
            self.set_selected(self._values.index(value))
        self._updating = False

    def _on_notify(self, *_change: object) -> None:
        if not self._updating:
            self._on_chosen(self._values[self.get_selected()])
