"""Live graphics card readings for the ZenBook settings service.

Everything here only reads. A sleeping card is never asked for more than its
power state, because a query would wake it and cost battery.
"""

from __future__ import annotations

import csv
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from operator import attrgetter
from pathlib import Path

from asus_settings_hardware import Hardware, read_int, read_text
from asus_settings_rates import Counters, Reading, known

INTEL, AMD, NVIDIA = "0x8086", "0x1002", "0x10de"
VENDOR_NAMES = {INTEL: "Intel", AMD: "AMD", NVIDIA: "NVIDIA"}
GENERIC_NAMES = {INTEL: "Intel Graphics", AMD: "AMD Radeon Graphics", NVIDIA: "NVIDIA Graphics"}
NVIDIA_FIELDS = {
    "temperature": ("temperature.gpu", float),
    "load": ("utilization.gpu", int),
    "clock": ("clocks.gr", int),
    "power": ("power.draw", float),
    "memory_used": ("memory.used", int),
    "memory_total": ("memory.total", int),
}
MEBIBYTE = 1024 * 1024
QUERY_TIMEOUT = 5
ANSWER_SECONDS = 0.3
FRESH_SECONDS = 10
# Questions keep an idle card awake; a pause this long lets it fall asleep.
IDLE_PAUSE_SECONDS = 20


def _scaled(path: Path | None, divisor: int) -> float | None:
    value = read_int(path)
    return None if value is None else value / divisor


def _whole(value: float | None) -> int | None:
    return None if value is None else round(value)


def _first_nonzero(*paths: Path) -> int | None:
    return next((value for value in map(read_int, paths) if value), None)


def _number(text: str, kind: Callable[[str], float]) -> float | None:
    """A field of nvidia-smi, which writes ``[N/A]`` for missing sensors."""
    try:
        return kind(text.strip())
    except ValueError:
        return None


def parse_nvidia(output: str) -> Reading:
    """Turn one CSV line of nvidia-smi into readings."""
    fields = next(csv.reader(output.splitlines()), [])
    if len(fields) != len(NVIDIA_FIELDS):
        return {}
    return {name: _number(text, kind) for text, (name, (_field, kind)) in zip(fields, NVIDIA_FIELDS.items(), strict=True)}


def query_nvidia(address: str) -> Reading:
    """Ask the NVIDIA driver about one card; it has no sysfs sensors."""
    tool = shutil.which("nvidia-smi")
    if tool is None:
        return {}
    fields = ",".join(field for field, _kind in NVIDIA_FIELDS.values())
    command = [tool, f"--id={address}", f"--query-gpu={fields}", "--format=csv,noheader,nounits"]
    try:
        result = subprocess.run(
            command,
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=QUERY_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    return parse_nvidia(result.stdout)


class GraphicsCard:
    """One card below /sys/class/drm."""

    def __init__(self, card: Path, root: Path, counters: Counters) -> None:
        self._card = card
        self._device = card / "device"
        self._root = root
        self._counters = counters
        self.address = self._device.resolve().name
        self.vendor = read_text(self._device / "vendor") or ""

    @property
    def supported(self) -> bool:
        """Whether the vendor is known; virtual displays are not."""
        return self.vendor in VENDOR_NAMES

    @property
    def asleep(self) -> bool:
        """Whether the kernel has powered the card down."""
        return read_text(self._device / "power" / "runtime_status") == "suspended"

    @property
    def may_sleep(self) -> bool:
        """Whether this is a separate card that the kernel may power down."""
        if self.vendor == INTEL:
            return False
        if self._uses_nvidia_driver:
            return bool(re.search(r"^Runtime D3 status:\s*Enabled", self._nvidia_file("power"), re.MULTILINE))
        return read_text(self._device / "power" / "control") == "auto"

    @property
    def _uses_nvidia_driver(self) -> bool:
        return (self._device / "driver").resolve().name == "nvidia"

    def _nvidia_file(self, name: str) -> str:
        return read_text(self._root / "proc" / "driver" / "nvidia" / "gpus" / self.address / name) or ""

    @property
    def shares_sensor(self) -> bool:
        """Intel graphics inside the processor have no sensor of their own."""
        return self.vendor == INTEL and self.address.startswith("0000:00:")

    # Name --------------------------------------------------------------------

    def name(self) -> str:
        """Product name from the driver or the udev hardware database."""
        model = re.search(r"^Model:\s*(\S.*)$", self._nvidia_file("information"), re.MULTILINE)
        if model:
            return model[1].removesuffix(" Laptop GPU")
        return self._database_name() or GENERIC_NAMES[self.vendor]

    def _database_name(self) -> str | None:
        entry = read_text(self._root / "run" / "udev" / "data" / f"+pci:{self.address}") or ""
        # Written as "chip code name [product name / other product name]".
        product = re.search(r"^E:ID_MODEL_FROM_DATABASE=.*\[(.+)\]$", entry, re.MULTILINE)
        return f"{VENDOR_NAMES[self.vendor]} {product[1].split(' / ')[0]}" if product else None

    # Readings ----------------------------------------------------------------

    def read(self, processor_temperature: float | None) -> Reading:
        """Current readings; unavailable ones are None."""
        if self.vendor == INTEL:
            return self._read_intel(processor_temperature)
        if self._uses_nvidia_driver:
            return query_nvidia(self.address)
        return self._read_sysfs()

    def _sensor(self, name: str) -> Path | None:
        return next(iter(sorted((self._device / "hwmon").glob(f"hwmon*/{name}"))), None)

    def _read_sysfs(self) -> Reading:
        """The amdgpu files; nouveau offers only the temperature."""
        power = self._sensor("power1_average") or self._sensor("power1_input")
        return {
            "temperature": _scaled(self._sensor("temp1_input"), 1000),
            "load": read_int(self._device / "gpu_busy_percent"),
            "clock": _whole(_scaled(self._sensor("freq1_input"), 1000000)),
            "power": _scaled(power, 1000000),
            "memory_used": _whole(_scaled(self._device / "mem_info_vram_used", MEBIBYTE)),
            "memory_total": _whole(_scaled(self._device / "mem_info_vram_total", MEBIBYTE)),
        }

    def _read_intel(self, processor_temperature: float | None) -> Reading:
        i915, xe = self._card / "gt" / "gt0", self._device / "tile0" / "gt0"
        reading: Reading = {
            "load": self._intel_load((i915 / "rc6_residency_ms", xe / "gtidle" / "idle_residency_ms")),
            "clock": self._intel_clock((i915 / "rps_%s_freq_mhz", xe / "freq0" / "%s_freq", self._card / "gt_%s_freq_mhz")),
        }
        if not self.shares_sensor:
            return {**reading, "temperature": _scaled(self._sensor("temp1_input"), 1000)}
        return {
            **reading,
            "temperature": processor_temperature,
            "shared_sensor": True,
            # Intel calls the graphics part of the processor package "uncore".
            "power": self._counters.watts(self._root / "sys" / "class", "uncore"),
        }

    @staticmethod
    def _intel_clock(patterns: tuple[Path, ...]) -> int | None:
        # The actual clock is 0 between two frames; the requested one is steadier.
        return _first_nonzero(*(Path(str(path) % kind) for kind in ("act", "cur") for path in patterns))

    def _intel_load(self, idle_counters: tuple[Path, ...]) -> int | None:
        """The share of time that the card was not in its idle state."""
        idle = self._counters.rate(next((path for path in idle_counters if path.exists()), None))
        return None if idle is None else min(100, max(0, round(100 - idle / 10)))


class GraphicsMonitor:
    """Read every card on a worker thread.

    A graphics driver can hang for seconds, and the fan curve runs on the
    service's main loop, so that loop waits only briefly for an answer.
    """

    def __init__(self, hardware: Hardware, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._hardware = hardware
        self._monotonic = monotonic
        self._counters = Counters(monotonic)
        self._idle: dict[str, tuple[float, Reading]] = {}
        self._worker: threading.Thread | None = None
        self._latest: tuple[float, list[Reading]] = (0.0, [])

    def readings(self) -> list[Reading]:
        """The newest readings, in slot order; empty when there are none."""
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._sample, name="graphics", daemon=True)
            self._worker.start()
        self._worker.join(ANSWER_SECONDS)
        taken, cards = self._latest
        return cards if self._monotonic() - taken <= FRESH_SECONDS else []

    def _sample(self) -> None:
        cards = [self._describe(card) for card in self.cards()]
        self._latest = (self._monotonic(), cards)

    def cards(self) -> list[GraphicsCard]:
        """Supported cards in slot order."""
        directory = self._hardware.sysfs_class
        root = directory.parent.parent
        # Connectors such as card0-eDP-1 are listed there too.
        paths = [path for path in directory.glob("drm/card*") if "-" not in path.name]
        cards = [GraphicsCard(path, root, self._counters) for path in paths]
        return sorted(filter(attrgetter("supported"), cards), key=attrgetter("address"))

    def _describe(self, card: GraphicsCard) -> Reading:
        if card.asleep:
            self._idle.pop(card.address, None)
            return {"name": card.name(), "asleep": True}
        return known({"name": card.name(), "asleep": False, **self._read(card)})

    def _read(self, card: GraphicsCard) -> Reading:
        now = self._monotonic()
        since, reading = self._idle.get(card.address, (now - IDLE_PAUSE_SECONDS, {}))
        if now - since < IDLE_PAUSE_SECONDS:
            return reading
        reading = card.read(self._hardware.temperature())
        self._idle.pop(card.address, None)
        load = reading.get("load")
        if card.may_sleep and isinstance(load, int) and not load:
            self._idle[card.address] = (now, reading)
        return reading
