"""Subpage that edits the custom fan curve."""

from collections.abc import Callable

from asus_fan_curve import DEFAULT_CURVE, LEVELS, MAX_START, MIN_START
from asus_i18n import gettext_message
from asus_settings_curve_model import CurveModel
from asus_settings_curve_view import CurveView
from asus_settings_gtk import Adw, GLib, Gtk
from asus_settings_widgets import level_name, show_switch

SAVE_DELAY_MS = 400


class StepRow(Adw.ActionRow):
    """One cooling level: a switch and the temperature that starts it."""

    __gtype_name__ = "AsusStepRow"

    def __init__(self, level: str, model: CurveModel, on_edited: Callable[[], None]) -> None:
        super().__init__(title=level_name(level))
        self._level = level
        self._model = model
        self._on_edited = on_edited
        self._updating = False
        self._spin = Gtk.SpinButton.new_with_range(MIN_START, MAX_START, 1)
        self._spin.set_valign(Gtk.Align.CENTER)
        self._spin.connect("value-changed", self._on_value)
        self._switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._switch.connect("notify::active", self._on_switch)
        for widget in (self._spin, self._switch):
            widget.update_property([Gtk.AccessibleProperty.LABEL], [level_name(level)])
            self.add_suffix(widget)

    def refresh(self) -> None:
        """Show the model; rows never hold their own copy of it."""
        self._updating = True
        enabled = self._level in self._model.enabled
        adjustable = enabled and not self._model.is_lowest(self._level)
        show_switch(self._switch, enabled)
        self._switch.set_sensitive(not enabled or self._model.can_disable(self._level))
        self._spin.set_visible(adjustable)
        self.set_subtitle(gettext_message("Starts at (°C)") if adjustable else "")
        if adjustable:
            self._spin.set_range(*self._model.limits(self._level))
            self._spin.set_value(self._model.start(self._level))
        self._updating = False

    def _on_value(self, spin: Gtk.SpinButton) -> None:
        if not self._updating:
            self._model.move(self._level, spin.get_value())
            self._on_edited()

    def _on_switch(self, switch: Gtk.Switch, _property: object) -> None:
        if not self._updating:
            self._model.set_enabled(self._level, switch.get_active())
            self._on_edited()


class CurvePage(Adw.NavigationPage):
    """Graph, step rows and reset; edits are saved shortly after they stop."""

    __gtype_name__ = "AsusCurvePage"

    def __init__(self, on_saved: Callable[[dict[str, int]], None]) -> None:
        super().__init__(title=gettext_message("Custom curve"), tag="curve")
        self._on_saved = on_saved
        self._save_timer = 0
        self.model = CurveModel()
        self.view = CurveView(self.model, self._on_edited)
        self._rows = {level: StepRow(level, self.model, self._on_edited) for level in LEVELS}
        self.set_child(self._build())

    def _build(self) -> Adw.ToolbarView:
        page = Adw.PreferencesPage()
        graph = Adw.PreferencesGroup()
        card = Gtk.Box(css_classes=["card"])
        self.view.update_property([Gtk.AccessibleProperty.LABEL], [gettext_message("Custom curve")])
        card.append(self.view)
        graph.add(card)
        page.add(graph)
        steps = Adw.PreferencesGroup(
            description=" ".join(
                (
                    gettext_message("Performance also lets the processor draw more power, so it can run hotter."),
                    gettext_message("At 95 °C the fan always runs at full speed."),
                )
            )
        )
        for row in self._rows.values():
            steps.add(row)
        page.add(steps)
        toolbar = Adw.ToolbarView(content=page)
        header = Adw.HeaderBar()
        reset = Gtk.Button(label=gettext_message("Reset"))
        reset.connect("clicked", self._on_reset)
        header.pack_end(reset)
        toolbar.add_top_bar(header)
        return toolbar

    @property
    def editing(self) -> bool:
        """Whether an edit is still waiting to be saved."""
        return bool(self._save_timer)

    def flush(self) -> None:
        """Save a pending edit now, because the window is closing."""
        if self.editing:
            GLib.source_remove(self._save_timer)
            self._save()

    def show_state(self, state: dict) -> None:
        """Follow the service, except while the user is editing."""
        self.view.set_temperature(state.get("temperature"))
        if self.editing:
            return
        self.model.available = [level for level in LEVELS if level in state["fan_modes"]]
        self.model.load(state["curve"])
        self._refresh()

    def _refresh(self) -> None:
        for level, row in self._rows.items():
            row.set_visible(level in self.model.available)
            row.refresh()
        self.view.queue_draw()

    def _on_reset(self, _button: Gtk.Button) -> None:
        self.model.load(DEFAULT_CURVE)
        self._on_edited()

    def _on_edited(self) -> None:
        self._refresh()
        if self._save_timer:
            GLib.source_remove(self._save_timer)
        self._save_timer = GLib.timeout_add(SAVE_DELAY_MS, self._save)

    def _save(self) -> bool:
        self._save_timer = 0
        self._on_saved(self.model.curve())
        return GLib.SOURCE_REMOVE
