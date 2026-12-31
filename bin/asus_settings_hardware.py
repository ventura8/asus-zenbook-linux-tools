"""Sysfs access for the ZenBook settings service.

Callers pass validated values only. Every write is read back, because the
ASUS firmware accepts some writes without applying them.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

PWM_FULL = 0
PWM_AUTO = 2
PROFILE_VALUES = {"balanced": 0, "performance": 1, "quiet": 2}
PROFILE_NAMES = {value: name for name, value in PROFILE_VALUES.items()}
PPD_NAMES = {"balanced": "balanced", "performance": "performance", "quiet": "power-saver"}
CPU_SENSORS = ("coretemp", "k10temp", "zenpower")
COMMAND_TIMEOUT = 5


class HardwareError(RuntimeError):
    """A control is missing or did not accept the requested value."""


def read_text(path: Path | None) -> str | None:
    """Return stripped file content, or None when it cannot be read."""
    if path is None:
        return None
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def read_int(path: Path | None) -> int | None:
    """Return a sysfs integer, or None when missing or malformed."""
    text = read_text(path)
    try:
        return int(text) if text is not None else None
    except ValueError:
        return None


def write_verified(path: Path | None, value: int) -> None:
    """Write an integer and fail unless the kernel reports it back."""
    if path is None:
        raise HardwareError("control not available")
    try:
        path.write_text(f"{value}\n", encoding="utf-8")
    except OSError as error:
        raise HardwareError(f"{path.name} rejected the value") from error
    if read_int(path) != value:
        raise HardwareError(f"{path.name} did not keep the value")


def run_command(command: list[str]) -> bool:
    """Run a fixed helper command and report whether it succeeded."""
    try:
        result = subprocess.run(
            command,
            env={**os.environ, "ASUS_SCREENPAD_QUIET": "1"},
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=COMMAND_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return not result.returncode


def _first_existing(paths: list[Path]) -> Path | None:
    return next((path for path in paths if path.exists()), None)


class Hardware:
    """Locate and drive the controls below one sysfs root."""

    def __init__(self, sysfs_root: str | None = None, helper_dir: str | None = None) -> None:
        root = Path(sysfs_root or os.environ.get("ASUS_SETTINGS_SYSFS_ROOT") or "/sys")
        self.sysfs_root = root
        self._class = root / "class"
        self.sysfs_class = self._class
        self._platform = root / "devices" / "platform"
        self._helpers = Path(helper_dir or Path(__file__).resolve().parent)

    def _hwmon(self, name: str) -> Path | None:
        # hwmon numbers change between boots, so match the driver name each time.
        for directory in sorted((self._class / "hwmon").glob("hwmon*")):
            if read_text(directory / "name") == name:
                return directory
        return None

    def fan_file(self, name: str) -> Path | None:
        """One file of the ASUS fan driver, or None when it does not exist."""
        directory = self._hwmon("asus")
        return _first_existing([directory / name]) if directory else None

    def _profile_file(self) -> Path | None:
        return _first_existing([self._platform / driver / "throttle_thermal_policy" for driver in ("asus-nb-wmi", "asus-wmi")])

    # Cooling -----------------------------------------------------------------

    def temperature(self) -> float | None:
        """CPU package temperature in °C."""
        for name in CPU_SENSORS:
            directory = self._hwmon(name)
            value = read_int(directory / "temp1_input") if directory else None
            if value is not None:
                return value / 1000
        return None

    def fan_rpm(self) -> int | None:
        """CPU fan speed; the only fan this firmware reports."""
        return read_int(self.fan_file("fan1_input"))

    def fan_signature(self) -> tuple[int | None, int | None]:
        """Raw (profile, fan override) pair, to notice changes made elsewhere."""
        return read_int(self._profile_file()), read_int(self.fan_file("pwm1_enable"))

    def fan_modes(self) -> list[str]:
        """Modes this laptop supports, mildest first."""
        modes = ["quiet", "balanced", "performance"] if self._profile_file() else []
        if self.fan_file("pwm1_enable"):
            modes.append("full")
        return modes

    def fan_mode(self) -> str | None:
        """Current mode; the full-speed override wins over the profile."""
        profile, override = self.fan_signature()
        if override == PWM_FULL:
            return "full"
        return PROFILE_NAMES.get(profile) if profile is not None else None

    def set_automatic_fan(self) -> None:
        """Hand the fan back to the firmware."""
        path = self.fan_file("pwm1_enable")
        if path is not None and read_int(path) != PWM_AUTO:
            write_verified(path, PWM_AUTO)

    def set_full_fan(self) -> None:
        """Run the fan at full speed whatever the profile says."""
        write_verified(self.fan_file("pwm1_enable"), PWM_FULL)

    def _set_profile(self, mode: str) -> None:
        # Prefer power-profiles-daemon so the desktop power menu stays in sync.
        wanted, path = PROFILE_VALUES[mode], self._profile_file()
        if shutil.which("powerprofilesctl"):
            run_command(["powerprofilesctl", "set", PPD_NAMES[mode]])
        if read_int(path) != wanted:
            write_verified(path, wanted)

    def set_fan_mode(self, mode: str) -> None:
        """Apply one of ``fan_modes()``."""
        if mode not in self.fan_modes():
            raise HardwareError("fan mode not available")
        if mode == "full":
            self.set_full_fan()
            return
        self.set_automatic_fan()
        self._set_profile(mode)

    # Battery -----------------------------------------------------------------

    def _battery(self) -> Path | None:
        found = sorted((self._class / "power_supply").glob("BAT*/charge_control_end_threshold"))
        return found[0].parent if found else None

    def _battery_file(self, name: str) -> Path | None:
        battery = self._battery()
        return battery / name if battery else None

    def battery_limit(self) -> int | None:
        """Charge limit in percent."""
        return read_int(self._battery_file("charge_control_end_threshold"))

    def set_battery_limit(self, percent: int) -> None:
        """Stop charging at ``percent``."""
        write_verified(self._battery_file("charge_control_end_threshold"), percent)

    def battery_full(self) -> bool:
        """Whether the battery has reached a full charge."""
        capacity = read_int(self._battery_file("capacity"))
        full = read_text(self._battery_file("status")) == "Full"
        return full or (capacity is not None and capacity >= 100)

    def battery_health(self) -> int | None:
        """Full capacity compared with the design capacity, in percent."""
        for kind in ("energy", "charge"):
            full = read_int(self._battery_file(f"{kind}_full"))
            design = read_int(self._battery_file(f"{kind}_full_design"))
            if full and design:
                return min(100, round(full * 100 / design))
        return None

    def battery_cycles(self) -> int | None:
        """Charge cycles, when the battery reports them."""
        return read_int(self._battery_file("cycle_count")) or None

    # Keyboard ----------------------------------------------------------------

    def _keyboard(self) -> Path:
        return self._class / "leds" / "asus::kbd_backlight"

    def keyboard_backlight(self) -> int | None:
        """Current keyboard backlight level."""
        return read_int(self._keyboard() / "brightness")

    def keyboard_max(self) -> int:
        """Highest keyboard backlight level, 0 when there is no backlight."""
        return read_int(self._keyboard() / "max_brightness") or 0

    def set_keyboard_backlight(self, level: int) -> None:
        """Set the keyboard backlight level."""
        write_verified(self._keyboard() / "brightness", level)

    # ScreenPad ---------------------------------------------------------------

    def _screenpad(self) -> Path | None:
        return _first_existing(
            [
                self._class / "backlight" / "asus_screenpad",
                self._class / "leds" / "asus::screenpad",
            ]
        )

    def screenpad_percent(self) -> int | None:
        """ScreenPad brightness in percent; 0 is off, None is no ScreenPad."""
        directory = self._screenpad()
        if directory is None:
            return None
        value = read_int(directory / "brightness")
        maximum = read_int(directory / "max_brightness")
        if value is None or not maximum:
            return None
        return max(1, round(value * 100 / maximum)) if value else 0

    def set_screenpad_percent(self, percent: int) -> None:
        """Set ScreenPad brightness through the helpers that also persist it."""
        current, directory = self.screenpad_percent(), self._screenpad()
        if current is None or directory is None:
            raise HardwareError("ScreenPad not available")
        if not percent:
            self._screenpad_off(current)
            return
        maximum = read_int(directory / "max_brightness") or 0
        level = max(1, round(percent * maximum / 100))
        self._run_helper("asus-screenpad-brightness.sh", "set", str(level))

    def _screenpad_off(self, current: int) -> None:
        if current > 0:
            self._run_helper("asus-screenpad-toggle.sh")

    def _run_helper(self, name: str, *arguments: str) -> None:
        if not run_command([str(self._helpers / name), *arguments]):
            raise HardwareError(f"{name} failed")
