"""Live processor and memory readings for the ZenBook settings service."""

from __future__ import annotations

import re
import time
from collections.abc import Callable

from asus_settings_hardware import Hardware, read_int, read_text
from asus_settings_rates import Counters, Reading, known

# Columns 4 and 5 of /proc/stat: idle, and idle while waiting for a disk.
IDLE_COLUMNS = slice(3, 5)
# Later columns repeat guest time that the first eight already contain.
ALL_COLUMNS = slice(0, 8)
KIBIBYTES = 1024
# What vendors add to the product name: marks, base clock and core count.
NAME_EXTRAS = re.compile(r"\((?:R|TM|r|tm)\)| CPU\b| @.*$| \d+-Core Processor.*$| with Radeon.*$| w/ Radeon.*$")


class ProcessorMonitor:
    """Name, load, average clock and power, plus the memory in use."""

    def __init__(self, hardware: Hardware, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._class = hardware.sysfs_class
        self._cpus = self._class.parent / "devices" / "system" / "cpu"
        self._proc = self._class.parent.parent / "proc"
        self._counters = Counters(monotonic)
        self._ticks: tuple[int, int] | None = None

    def reading(self) -> Reading:
        """Current readings; unavailable ones are absent."""
        return known(
            {
                "name": self.name(),
                "load": self.load(),
                "clock": self.clock(),
                "power": self._counters.watts(self._class, "package-0"),
                **self.memory(),
            }
        )

    def name(self) -> str | None:
        """Product name without marks and clocks."""
        model = re.search(r"^model name\s*:\s*(\S.*)$", read_text(self._proc / "cpuinfo") or "", re.MULTILINE)
        return " ".join(NAME_EXTRAS.sub("", model[1]).split()) if model else None

    def load(self) -> int | None:
        """Busy share of all cores since the previous call."""
        now = self._read_ticks()
        then, self._ticks = self._ticks or now, now
        total, idle = now[0] - then[0], now[1] - then[1]
        return min(100, max(0, round(100 * (total - idle) / total))) if total > 0 else None

    def _read_ticks(self) -> tuple[int, int]:
        """All time and idle time of all cores since the start."""
        first = (read_text(self._proc / "stat") or "").partition("\n")[0]
        ticks = [int(text) for text in re.findall(r"\b\d+\b", first)]
        return sum(ticks[ALL_COLUMNS]), sum(ticks[IDLE_COLUMNS])

    def clock(self) -> int | None:
        """Average of all cores in MHz."""
        values = [read_int(path) for path in self._cpus.glob("cpufreq/policy*/scaling_cur_freq")]
        clocks = [value for value in values if value]
        return round(sum(clocks) / len(clocks) / 1000) if clocks else None

    def memory(self) -> Reading:
        """Used and total memory in MiB; the file system cache counts as free."""
        fields = dict(re.findall(r"^(\w+):\s+(\d+) kB$", read_text(self._proc / "meminfo") or "", re.MULTILINE))
        if not {"MemTotal", "MemAvailable"} <= set(fields):
            return {}
        total, available = int(fields["MemTotal"]), int(fields["MemAvailable"])
        return {"memory_used": (total - available) // KIBIBYTES, "memory_total": total // KIBIBYTES}
