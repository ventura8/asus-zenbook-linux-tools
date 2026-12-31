"""Switch and slider for a fixed fan speed, on laptops that accept one."""

from collections.abc import Callable

from asus_fan_duty import MIN_PERCENT
from asus_i18n import gettext_message
from asus_settings_gtk import Adw
from asus_settings_widgets import SliderRow, SwitchRow


class PercentRows:
    """Two rows of the cooling group; the slider shows only while it matters."""

    def __init__(self, on_chosen: Callable[[bool, int], None]) -> None:
        self._switch = SwitchRow(
            gettext_message("Fixed fan speed"),
            gettext_message("Full speed takes over while the processor is hot"),
            lambda enabled: on_chosen(enabled, self._slider.value),
        )
        self._slider = SliderRow(gettext_message("Fan speed"), MIN_PERCENT, lambda percent: on_chosen(True, percent))
        self._slider.show_percentage()

    def add_to(self, group: Adw.PreferencesGroup) -> None:
        """Append both rows."""
        group.add(self._switch)
        group.add(self._slider)

    def show_state(self, state: dict) -> None:
        """Display the current speed, or hide what the laptop does not have."""
        percent, enabled = state.get("fan_percent"), state.get("fan_percent_enabled", False)
        self._switch.set_visible(percent is not None)
        self._slider.set_visible(enabled)
        self._switch.show_active(enabled)
        if percent is not None:
            self._slider.show_value(percent)
