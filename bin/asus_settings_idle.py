"""Turn the keyboard backlight off while nobody types, and back on after.

Only the fact that a key event happened is used; event contents are discarded.
"""

from __future__ import annotations

import errno
import os
from collections.abc import Callable
from pathlib import Path

from asus_settings_hardware import Hardware, read_text

KEY_A = 30


def is_keyboard(event_directory: Path) -> bool:
    """Whether a /sys/class/input/eventN device has letter keys."""
    words = (read_text(event_directory / "device" / "capabilities" / "key") or "0").split()
    # Words are hexadecimal, least significant last; KEY_A sits in the last one.
    return bool(int(words[-1], 16) >> KEY_A & 1)


def keyboard_nodes(sysfs_class: Path, device_root: Path) -> set[Path]:
    """Device nodes of every connected keyboard."""
    events = (sysfs_class / "input").glob("event*")
    return {device_root / event.name for event in events if is_keyboard(event)}


def drain(descriptor: int) -> bool:
    """Discard pending events; False when the device has gone away."""
    try:
        while os.read(descriptor, 4096):
            continue
    except OSError as error:
        return error.errno in (errno.EAGAIN, errno.EINTR)
    return False


class KeyboardIdle:
    """Decide when to switch the backlight off and restore it."""

    def __init__(self, hardware: Hardware, monotonic: Callable[[], float]) -> None:
        self._hardware = hardware
        self._monotonic = monotonic
        self._last_key = monotonic()
        self._restore_level = 0
        self.timeout = 0

    def configure(self, timeout: int) -> None:
        """Set the idle time in seconds; 0 keeps the backlight on."""
        self.wake()
        self.timeout = timeout

    def wake(self) -> None:
        """A key was pressed: restore the level the user had chosen."""
        self._last_key = self._monotonic()
        level, self._restore_level = self._restore_level, 0
        # A level other than 0 means it was changed meanwhile; keep that choice.
        if level and not self.shown_level():
            self._hardware.set_keyboard_backlight(level)

    def tick(self) -> None:
        """Switch off once the idle time has passed."""
        if not self.timeout or self._monotonic() - self._last_key < self.timeout:
            return
        level = self._hardware.keyboard_backlight() or 0
        if level:
            self._hardware.set_keyboard_backlight(0)
            self._restore_level = level

    def shown_level(self) -> int | None:
        """The chosen level, even while the light is off for idling."""
        return self._restore_level or self._hardware.keyboard_backlight()

    def forget(self) -> None:
        """The user picked a level: do not bring the old one back."""
        self._restore_level = 0
        self._last_key = self._monotonic()


class KeyWatcher:
    """Keep an event-loop watch on every keyboard, following hotplug."""

    def __init__(
        self,
        nodes: Callable[[], set[Path]],
        watch: Callable[[int, Callable[[int], bool]], int],
        unwatch: Callable[[int], object],
        on_key: Callable[[], None],
    ) -> None:
        self._nodes = nodes
        self._watch = watch
        self._unwatch = unwatch
        self._on_key = on_key
        self._open: dict[Path, tuple[int, int]] = {}

    def refresh(self, wanted: bool) -> None:
        """Open new keyboards and close vanished or unwanted ones."""
        present = self._nodes() if wanted else set()
        for node in set(self._open) - present:
            self._close(node)
        for node in present - set(self._open):
            self._add(node)

    def close(self) -> None:
        """Stop watching every keyboard."""
        self.refresh(False)

    def _add(self, node: Path) -> None:
        try:
            descriptor = os.open(node, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError:
            return
        self._open[node] = (descriptor, self._watch(descriptor, self._on_ready))

    def _close(self, node: Path) -> None:
        descriptor, source = self._open.pop(node)
        self._unwatch(source)
        os.close(descriptor)

    def _on_ready(self, descriptor: int) -> bool:
        if drain(descriptor):
            self._on_key()
            return True
        for node in [key for key, value in self._open.items() if value[0] == descriptor]:
            del self._open[node]
            os.close(descriptor)
        return False
