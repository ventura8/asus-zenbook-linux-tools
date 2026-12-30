"""Kernel counters as rates, shared by the processor and graphics readings."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from asus_settings_hardware import read_int, read_text

Reading = dict[str, object]


class Counters:
    """Turn ever-growing kernel counters into rates."""

    def __init__(self, monotonic: Callable[[], float]) -> None:
        self._monotonic = monotonic
        self._last: dict[Path, tuple[float, int]] = {}

    def rate(self, path: Path | None) -> float | None:
        """Growth per second since the previous call; None the first time."""
        value = read_int(path)
        if path is None or value is None:
            return None
        now = self._monotonic()
        then, before = self._last.get(path, (now, value))
        self._last[path] = (now, value)
        # A counter that wrapped around says nothing about this interval.
        return (value - before) / (now - then) if now > then and value >= before else None

    def watts(self, sysfs_class: Path, domain: str) -> float | None:
        """Power of one part of the processor package, such as "package-0"."""
        for directory in sorted((sysfs_class / "powercap").glob("intel-rapl:*")):
            if read_text(directory / "name") == domain:
                microwatts = self.rate(directory / "energy_uj")
                return None if microwatts is None else microwatts / 1000000
        return None


def known(reading: Reading) -> Reading:
    """Leave out what could not be read."""
    return {name: value for name, value in reading.items() if value is not None}
