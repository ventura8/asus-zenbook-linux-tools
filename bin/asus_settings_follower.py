"""Drive the fan along the saved curve and always hand it back."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from pathlib import Path

from asus_fan_curve import CurveController
from asus_settings_hardware import Hardware, HardwareError

_logger = logging.getLogger("asus_settings_follower")

RUNTIME_DIR = "/run/asus-zenbook-settings"


def curve_marker() -> Path:
    """File that exists only while the curve is driving the fan."""
    return Path(os.environ.get("ASUS_SETTINGS_RUNTIME_DIR") or RUNTIME_DIR) / "curve-active"


def restore_automatic_fan(hardware: Hardware) -> None:
    """After a crash, undo a full-speed override the curve left behind."""
    marker = curve_marker()
    if marker.exists():
        hardware.set_automatic_fan()
        marker.unlink(missing_ok=True)


class CurveFollower:
    """Apply curve steps; every failure ends in the firmware's own control."""

    def __init__(self, hardware: Hardware, monotonic: Callable[[], float]) -> None:
        self._hardware = hardware
        self._monotonic = monotonic
        self._controller: CurveController | None = None
        self._applied: tuple[int | None, int | None] | None = None
        self._sensor_lost = False

    @property
    def active(self) -> bool:
        """Whether the curve is driving the fan."""
        return self._controller is not None

    def start(self, curve: dict[str, int]) -> bool:
        """Follow a curve from now on; False when the fan refused it."""
        marker = curve_marker()
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
        self._controller = CurveController(curve)
        self._applied = None
        return self.tick()

    def release(self) -> None:
        """Stop following and give the fan back to the firmware."""
        if self.active:
            self._forget()
            self._hardware.set_automatic_fan()
            curve_marker().unlink(missing_ok=True)

    def _forget(self) -> None:
        self._controller = None
        self._applied = None

    def tick(self) -> bool:
        """Take one temperature sample; False when the curve has ended."""
        if self._controller is None:
            return False
        if self._changed_elsewhere():
            # The fan key or the desktop power menu was used: that choice wins.
            self._forget()
            curve_marker().unlink(missing_ok=True)
            return False
        temperature = self._hardware.temperature()
        if temperature is None:
            self._sensor_failed(self._controller)
            return True
        self._sensor_lost = False
        return self._follow(self._controller, temperature)

    def _changed_elsewhere(self) -> bool:
        return self._applied is not None and self._hardware.fan_signature() != self._applied

    def _sensor_failed(self, controller: CurveController) -> None:
        if not self._sensor_lost:
            _logger.warning("CPU temperature is unreadable; the firmware controls the fan.")
        self._sensor_lost = True
        self._applied = None
        controller.reset()
        self._hardware.set_automatic_fan()

    def _follow(self, controller: CurveController, temperature: float) -> bool:
        previous = controller.level
        level = controller.decide(temperature, self._monotonic())
        if level == previous and self._applied is not None:
            return True
        try:
            self._hardware.set_fan_mode(level)
        except HardwareError:
            _logger.warning("The fan did not accept a curve step.", exc_info=True)
            self.release()
            return False
        self._applied = self._hardware.fan_signature()
        return True
