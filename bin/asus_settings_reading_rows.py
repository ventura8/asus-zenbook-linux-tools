"""Rows with the live readings of the processor and the graphics cards."""

from collections.abc import Callable

from asus_i18n import gettext_message
from asus_settings_gtk import Adw, Gtk

# Rows keep their place between other rows, so they exist from the start: two
# built-in cards and one external card.
MOST_CARDS = 3


def _memory(reading: dict) -> str:
    """Memory in use and in total; both arrive in MiB."""
    amounts = f"{reading['memory_used'] / 1024:.1f} / {reading['memory_total'] / 1024:.0f} GB"
    return gettext_message("Memory: %s") % amounts


# In display order; each part needs the named reading.
PARTS: tuple[tuple[str, Callable[[dict], str]], ...] = (
    ("load", lambda reading: gettext_message("Load: %d%%") % reading["load"]),
    ("clock", lambda reading: f"{reading['clock']} MHz"),
    ("power", lambda reading: f"{reading['power']:.1f} W"),
    ("memory_total", _memory),
)


def details(reading: dict) -> str:
    """One line with every reading except the temperature."""
    return " · ".join(text(reading) for name, text in PARTS if name in reading)


def description(card: dict) -> str:
    """The text below the name of a card."""
    if card["asleep"]:
        return gettext_message("Turned off to save power")
    lines = [details(card)]
    if "shared_sensor" in card:
        lines.append(gettext_message("Uses the processor's temperature sensor"))
    return "\n".join(line for line in lines if line)


class ProcessorRow(Adw.ActionRow):
    """Name and activity; the large reading above shows the temperature."""

    __gtype_name__ = "AsusProcessorRow"

    def __init__(self) -> None:
        super().__init__(use_markup=False, visible=False, focusable=False)

    def show_reading(self, reading: dict) -> None:
        """Display the processor, or nothing when it is unknown."""
        self.set_visible("name" in reading)
        self.set_title(reading.get("name", ""))
        self.set_subtitle(details(reading))


class GpuRow(Adw.ActionRow):
    """Name, activity and temperature of one card."""

    __gtype_name__ = "AsusGpuRow"

    def __init__(self) -> None:
        super().__init__(use_markup=False, visible=False, focusable=False)
        self._temperature = Gtk.Label(css_classes=["title-3", "numeric"])
        self.add_suffix(self._temperature)

    def show_card(self, card: dict | None) -> None:
        """Display one card, or nothing."""
        self.set_visible(card is not None)
        if card is None:
            return
        self.set_title(card["name"])
        self.set_subtitle(description(card))
        temperature = card.get("temperature")
        self._temperature.set_label("–" if temperature is None else f"{temperature:.0f} °C")


class ReadingRows:
    """The processor and a fixed set of card rows, of which the present ones are visible."""

    def __init__(self) -> None:
        self._processor = ProcessorRow()
        self._cards = [GpuRow() for _ in range(MOST_CARDS)]

    def add_to(self, group: Adw.PreferencesGroup) -> None:
        """Append every row to a group."""
        for row in (self._processor, *self._cards):
            group.add(row)

    def show_state(self, state: dict) -> None:
        """Display the processor and the cards, in the order the service reports them."""
        self._processor.show_reading(state.get("cpu", {}))
        cards = state.get("gpus", [])
        for index, row in enumerate(self._cards):
            row.show_card(cards[index] if index < len(cards) else None)
