"""Behaviour of the ZenBook settings service, independent of D-Bus."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import NamedTuple

from asus_fan_curve import CurveError, validate_curve
from asus_fan_duty import MAX_PERCENT, MIN_PERCENT
from asus_settings_cpu import ProcessorMonitor
from asus_settings_fan_percent import PercentHolder
from asus_settings_follower import CurveFollower
from asus_settings_gpu import GraphicsMonitor
from asus_settings_hardware import Hardware, HardwareError
from asus_settings_idle import KeyboardIdle
from asus_settings_store import KEYBOARD_TIMEOUTS, SettingsStore

_logger = logging.getLogger("asus_settings_core")

BATTERY_LIMITS = (60, 80, 100)
FULL_CHARGE_SECONDS = 24 * 3600


class InvalidRequest(ValueError):
    """The caller asked for a value outside the supported choices."""


class FanDrivers(NamedTuple):
    """Everything that can drive the fan; at most one is active."""

    curve: CurveFollower
    percent: PercentHolder


class SettingsCore:
    """Validate requests, drive the hardware and remember the choices."""

    def __init__(
        self,
        hardware: Hardware,
        store: SettingsStore,
        monotonic: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self.hardware = hardware
        self.store = store
        self.saved = store.load()
        self._wall = wall
        self.fan = FanDrivers(CurveFollower(hardware, monotonic), PercentHolder(hardware, monotonic))
        self.live: dict[str, Callable[[], object]] = {
            "cpu": ProcessorMonitor(hardware, monotonic).reading,
            "gpus": GraphicsMonitor(hardware, monotonic).readings,
        }
        self.keyboard = KeyboardIdle(hardware, monotonic)
        self.keyboard.configure(self.saved.keyboard_timeout)

    # Lifecycle ---------------------------------------------------------------

    def start(self) -> None:
        """Re-apply saved choices after boot; one failure must not stop others."""
        for restore in (self._restore_battery, self._restore_fan):
            try:
                restore()
            except (HardwareError, OSError):
                _logger.warning("A saved setting could not be restored.", exc_info=True)

    def _restore_battery(self) -> None:
        wanted = 100 if self.saved.full_charge_until else self.saved.battery_limit
        if wanted is not None and self.hardware.battery_limit() not in (None, wanted):
            self.hardware.set_battery_limit(wanted)

    def _restore_fan(self) -> None:
        self._restore_curve()
        if self.saved.fan_percent_enabled and self.fan.percent.supported:
            self.fan.percent.start(self.saved.fan_percent)

    def _restore_curve(self) -> None:
        if self.saved.curve_enabled:
            self._end_curve_when(not self.fan.curve.start(self.saved.curve))

    def stop(self) -> None:
        """Give the fan back to the firmware before exiting."""
        self.keyboard.configure(0)
        self._release_fan()

    def suspend(self) -> None:
        """Leave the firmware in charge while the laptop sleeps."""
        self._release_fan()

    def _release_fan(self) -> None:
        self.fan.curve.release()
        self.fan.percent.release()

    def resume(self) -> None:
        """Drive the fan afresh; temperatures changed during sleep."""
        self._restore_fan()

    @property
    def needs_ticks(self) -> bool:
        """Whether periodic work is pending."""
        return self.fan.curve.active or self.fan.percent.active or bool(self.keyboard.timeout) or self.saved.full_charge_until is not None

    def tick(self) -> None:
        """Periodic work; failures end in the firmware's own fan control."""
        if self.fan.curve.active:
            self._end_curve_when(not self.fan.curve.tick())
        self._check_percent()
        self.keyboard.tick()
        if self._full_charge_done():
            self._end_full_charge()

    # Curve -------------------------------------------------------------------

    def _end_curve_when(self, ended: bool) -> None:
        """Remember that the curve stopped, so it does not return after a restart."""
        if ended and self.saved.curve_enabled:
            self.saved.curve_enabled = False
            self.store.save(self.saved)

    def _check_percent(self) -> None:
        if self.fan.percent.active and not self.fan.percent.tick():
            self._forget_percent()

    def _forget_percent(self) -> None:
        """Remember that the fixed speed ended, so it does not return after a restart."""
        if self.saved.fan_percent_enabled:
            self.saved.fan_percent_enabled = False
            self.store.save(self.saved)

    # Requests ----------------------------------------------------------------

    def state(self) -> dict[str, object]:
        """Everything the settings window shows; unsupported controls are absent."""
        hardware = self.hardware
        values: dict[str, object] = {
            "fan_modes": hardware.fan_modes(),
            "fan_mode": hardware.fan_mode(),
            "temperature": hardware.temperature(),
            "fan_rpm": hardware.fan_rpm(),
            **{name: read() for name, read in self.live.items()},
            "curve": self.saved.curve,
            "curve_enabled": self.fan.curve.active,
            "fan_percent": self.saved.fan_percent if self.fan.percent.supported else None,
            "fan_percent_enabled": self.fan.percent.active,
            "battery_limit": self._shown_battery_limit(),
            "full_charge": self.saved.full_charge_until is not None,
            "battery_health": hardware.battery_health(),
            "battery_cycles": hardware.battery_cycles(),
            "keyboard": self.keyboard.shown_level(),
            "keyboard_max": hardware.keyboard_max(),
            "keyboard_timeout": self.saved.keyboard_timeout,
            "screenpad": hardware.screenpad_percent(),
        }
        return {name: value for name, value in values.items() if value is not None}

    def _shown_battery_limit(self) -> int | None:
        if self.saved.full_charge_until is not None:
            return self.saved.battery_limit
        return self.hardware.battery_limit()

    def set_fan_mode(self, mode: str) -> None:
        """A fixed mode replaces the curve and the fixed speed."""
        if mode not in self.hardware.fan_modes():
            raise InvalidRequest("fan mode")
        self._release_fan()
        self._end_curve_when(True)
        self._forget_percent()
        self.hardware.set_fan_mode(mode)

    def set_fan_curve(self, enabled: bool, raw: dict[str, int]) -> None:
        """Save the curve and start or stop following it."""
        try:
            curve = validate_curve(raw)
        except CurveError as error:
            raise InvalidRequest(str(error)) from error
        if not set(curve) <= set(self.hardware.fan_modes()):
            raise InvalidRequest("cooling level not available")
        if enabled:
            self.fan.percent.release()
            self._forget_percent()
        self.saved.curve = curve
        self.saved.curve_enabled = enabled
        self.store.save(self.saved)
        self.fan.curve.release()
        self._restore_curve()

    def set_fan_percent(self, enabled: bool, percent: int) -> None:
        """Save a fixed fan speed and start or stop holding it."""
        if not self.fan.percent.supported or not MIN_PERCENT <= percent <= MAX_PERCENT:
            raise InvalidRequest("fan percentage")
        if enabled:
            self.fan.curve.release()
            self._end_curve_when(True)
            self.fan.percent.start(percent)
        else:
            self.fan.percent.release()
        self.saved.fan_percent = percent
        self.saved.fan_percent_enabled = enabled
        self.store.save(self.saved)

    def set_battery_limit(self, percent: int) -> None:
        """Save and apply a charge limit; ends a pending full charge."""
        if percent not in BATTERY_LIMITS:
            raise InvalidRequest("battery limit")
        self.hardware.set_battery_limit(percent)
        self.saved.battery_limit = percent
        self.saved.full_charge_until = None
        self.store.save(self.saved)

    def set_full_charge(self, enabled: bool) -> None:
        """Charge to 100% once, or cancel and return to the saved limit."""
        if not enabled:
            self._end_full_charge()
            return
        current = self.hardware.battery_limit()
        if current is None or current >= 100:
            raise InvalidRequest("full charge")
        # Save first: after a crash the limit must still come back.
        self.saved.battery_limit = current
        self.saved.full_charge_until = self._wall() + FULL_CHARGE_SECONDS
        self.store.save(self.saved)
        self.hardware.set_battery_limit(100)

    def _full_charge_done(self) -> bool:
        deadline = self.saved.full_charge_until
        if deadline is None:
            return False
        return self._wall() >= deadline or self.hardware.battery_full()

    def _end_full_charge(self) -> None:
        if self.saved.full_charge_until is None:
            return
        if self.saved.battery_limit is not None:
            self.hardware.set_battery_limit(self.saved.battery_limit)
        self.saved.full_charge_until = None
        self.store.save(self.saved)

    def set_keyboard_backlight(self, level: int) -> None:
        """Set the keyboard backlight level."""
        if not 0 <= level <= self.hardware.keyboard_max():
            raise InvalidRequest("keyboard backlight")
        self.keyboard.forget()
        self.hardware.set_keyboard_backlight(level)

    def set_keyboard_timeout(self, seconds: int) -> None:
        """Switch the backlight off after this long without typing; 0 is never."""
        if seconds not in KEYBOARD_TIMEOUTS:
            raise InvalidRequest("keyboard timeout")
        self.keyboard.configure(seconds)
        self.saved.keyboard_timeout = seconds
        self.store.save(self.saved)

    def set_screenpad(self, percent: int) -> None:
        """Set ScreenPad brightness; 0 turns it off."""
        if not 0 <= percent <= 100:
            raise InvalidRequest("ScreenPad brightness")
        self.hardware.set_screenpad_percent(percent)
