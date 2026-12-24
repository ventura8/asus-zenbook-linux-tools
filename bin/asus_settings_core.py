#!/usr/bin/env python3
"""Behaviour of the ZenBook settings service, independent of D-Bus."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from pathlib import Path

from asus_fan_curve import CurveController, CurveError, validate_curve
from asus_settings_hardware import Hardware, HardwareError
from asus_settings_idle import KeyboardIdle
from asus_settings_store import KEYBOARD_TIMEOUTS, SettingsStore

_logger = logging.getLogger("asus_settings_core")

BATTERY_LIMITS = (60, 80, 100)
FULL_CHARGE_SECONDS = 24 * 3600
RUNTIME_DIR = "/run/asus-zenbook-settings"


class InvalidRequest(ValueError):
    """The caller asked for a value outside the supported choices."""


def curve_marker() -> Path:
    """File that exists only while the curve is driving the fan."""
    return Path(os.environ.get("ASUS_SETTINGS_RUNTIME_DIR") or RUNTIME_DIR) / "curve-active"


def restore_automatic_fan(hardware: Hardware) -> None:
    """After a crash, undo a full-speed override the curve left behind."""
    marker = curve_marker()
    if marker.exists():
        hardware.set_automatic_fan()
        marker.unlink(missing_ok=True)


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
        self._monotonic = monotonic
        self._wall = wall
        self._controller: CurveController | None = None
        self._applied: tuple[int | None, int | None] | None = None
        self._sensor_lost = False
        self.keyboard = KeyboardIdle(hardware, monotonic)
        self.keyboard.configure(self.saved.keyboard_timeout)

    # Lifecycle ---------------------------------------------------------------

    def start(self) -> None:
        """Re-apply saved choices after boot; one failure must not stop others."""
        for restore in (self._restore_battery, self._restore_curve):
            try:
                restore()
            except (HardwareError, OSError):
                _logger.warning("A saved setting could not be restored.", exc_info=True)

    def _restore_battery(self) -> None:
        wanted = 100 if self.saved.full_charge_until else self.saved.battery_limit
        if wanted is not None and self.hardware.battery_limit() not in (None, wanted):
            self.hardware.set_battery_limit(wanted)

    def _restore_curve(self) -> None:
        if self.saved.curve_enabled:
            self._start_curve()

    def stop(self) -> None:
        """Give the fan back to the firmware before exiting."""
        self.keyboard.configure(0)
        self._release_fan()

    def suspend(self) -> None:
        """Leave the firmware in charge while the laptop sleeps."""
        self._release_fan()

    def resume(self) -> None:
        """Start the curve afresh; temperatures changed during sleep."""
        self._restore_curve()

    @property
    def needs_ticks(self) -> bool:
        """Whether periodic work is pending."""
        pending = (self._controller, self.saved.full_charge_until, self.keyboard.timeout or None)
        return any(item is not None for item in pending)

    def tick(self) -> None:
        """Periodic work; failures end in the firmware's own fan control."""
        if self._controller is not None:
            self._tick_curve(self._controller)
        self.keyboard.tick()
        if self._full_charge_done():
            self._end_full_charge()

    # Curve -------------------------------------------------------------------

    def _start_curve(self) -> None:
        marker = curve_marker()
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
        self._controller = CurveController(self.saved.curve)
        self._applied = None
        self._tick_curve(self._controller)

    def _release_fan(self) -> None:
        if self._controller is None:
            return
        self._controller = None
        self._applied = None
        self.hardware.set_automatic_fan()
        curve_marker().unlink(missing_ok=True)

    def _turn_curve_off(self) -> None:
        self.saved.curve_enabled = False
        self.store.save(self.saved)

    def _tick_curve(self, controller: CurveController) -> None:
        if self._changed_elsewhere():
            # The fan key or the desktop power menu was used: that choice wins.
            self._controller = None
            self._applied = None
            curve_marker().unlink(missing_ok=True)
            self._turn_curve_off()
            return
        temperature = self.hardware.temperature()
        if temperature is None:
            self._sensor_failed()
            return
        self._sensor_lost = False
        self._follow(controller, temperature)

    def _changed_elsewhere(self) -> bool:
        return self._applied is not None and self.hardware.fan_signature() != self._applied

    def _sensor_failed(self) -> None:
        if not self._sensor_lost:
            _logger.warning("CPU temperature is unreadable; the firmware controls the fan.")
        self._sensor_lost = True
        self.hardware.set_automatic_fan()
        self._applied = None

    def _follow(self, controller: CurveController, temperature: float) -> None:
        previous = controller.level
        level = controller.decide(temperature, self._monotonic())
        if level == previous and self._applied is not None:
            return
        try:
            self.hardware.set_fan_mode(level)
        except HardwareError:
            _logger.warning("The fan did not accept a curve step.", exc_info=True)
            self._release_fan()
            self._turn_curve_off()
            return
        self._applied = self.hardware.fan_signature()

    # Requests ----------------------------------------------------------------

    def state(self) -> dict[str, object]:
        """Everything the settings window shows; unsupported controls are absent."""
        hardware = self.hardware
        values: dict[str, object] = {
            "fan_modes": hardware.fan_modes(),
            "fan_mode": hardware.fan_mode(),
            "temperature": hardware.temperature(),
            "fan_rpm": hardware.fan_rpm(),
            "curve": self.saved.curve,
            "curve_enabled": self._controller is not None,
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
        """A fixed mode replaces the curve."""
        if mode not in self.hardware.fan_modes():
            raise InvalidRequest("fan mode")
        self._release_fan()
        if self.saved.curve_enabled:
            self._turn_curve_off()
        self.hardware.set_fan_mode(mode)

    def set_fan_curve(self, enabled: bool, raw: dict[str, int]) -> None:
        """Save the curve and start or stop following it."""
        try:
            curve = validate_curve(raw)
        except CurveError as error:
            raise InvalidRequest(str(error)) from error
        if not set(curve) <= set(self.hardware.fan_modes()):
            raise InvalidRequest("cooling level not available")
        self.saved.curve = curve
        self.saved.curve_enabled = enabled
        self.store.save(self.saved)
        self._release_fan()
        self._restore_curve()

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
