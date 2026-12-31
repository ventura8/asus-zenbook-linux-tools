"""Hold the fan at a percentage, with full speed whenever the processor is hot."""

from __future__ import annotations

import itertools
import logging
import threading
from collections import deque
from collections.abc import Callable
from statistics import fmean

from asus_fan_curve import HOLD_SECONDS
from asus_fan_duty import FirmwareDuty, PwmDuty, find_duty_control
from asus_settings_follower import curve_marker
from asus_settings_hardware import Hardware, HardwareError

_logger = logging.getLogger("asus_settings_fan_percent")

# Fast laptop processors work at 85-95 °C all day and slow themselves down at 100 °C.
HOT_AT = 95
CRITICAL_AT = 98
COOL_BELOW = 88
AVERAGED_SAMPLES = 10
CHECK_SECONDS = 1.0
STOP_SECONDS = 10


class HeatGuard:
    """Decide when a fixed speed is too little.

    The temperature spikes for a moment on every burst of work, so the average of the
    last samples counts, or two critical ones in a row. The fixed speed returns after
    HOLD_SECONDS below COOL_BELOW.
    """

    def __init__(self, monotonic: Callable[[], float]) -> None:
        self._monotonic = monotonic
        self._hot = False
        self._samples: deque[float] = deque(maxlen=AVERAGED_SAMPLES)
        self._cool_since: float | None = None

    def reset(self) -> None:
        """Forget earlier samples."""
        self._hot = False
        self._samples.clear()
        self._cool_since = None

    def sample(self, temperature: float) -> bool:
        """Whether the fan must run at full speed."""
        self._samples.append(temperature)
        if self._too_hot():
            self._hot = True
        if self._stayed_cool(temperature):
            self._hot = False
        return self._hot

    def _too_hot(self) -> bool:
        samples = list(self._samples)
        if len(samples) == AVERAGED_SAMPLES and fmean(samples) >= HOT_AT:
            return True
        return len(samples) > 1 and min(samples[-2:]) >= CRITICAL_AT

    def _stayed_cool(self, temperature: float) -> bool:
        if temperature >= COOL_BELOW:
            self._cool_since = None
            return False
        now = self._monotonic()
        if self._cool_since is None:
            self._cool_since = now
        return now - self._cool_since >= HOLD_SECONDS


class PercentHolder:
    """Write the percentage from a thread that also watches the temperature.

    Both live in one thread, so a slow fan can never outlive the heat check.
    """

    def __init__(self, hardware: Hardware, monotonic: Callable[[], float]) -> None:
        self._hardware = hardware
        self._control = find_duty_control(hardware)
        self._percent = 0
        self._guard = HeatGuard(monotonic)
        # The mode in force and the fan files it left, to notice changes made elsewhere.
        self._applied: tuple[str, tuple[int | None, int | None]] = ("", (None, None))
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    @property
    def supported(self) -> bool:
        """Whether this laptop accepts a percentage."""
        return self._control is not None

    @property
    def active(self) -> bool:
        """Whether a percentage is being held."""
        return self._thread is not None

    # Main thread -------------------------------------------------------------

    def start(self, percent: int) -> None:
        """Hold a percentage from now on; raises HardwareError when refused."""
        self._percent = percent
        if self._control is None or self.tick():
            return
        marker = curve_marker()
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
        self._guard.reset()
        try:
            self._control.open()
            self._enter("hold")
            self._control.verify(percent)
        except (HardwareError, OSError):
            self._clean_up()
            raise
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="fan-percent", daemon=True)
        self._thread.start()

    def release(self) -> None:
        """Stop holding and give the fan back to the firmware."""
        if self._thread is None:
            return
        self._stop.set()
        self._thread.join(STOP_SECONDS)
        self._thread = None
        self._clean_up()

    def tick(self) -> bool:
        """False when holding has ended by itself."""
        if self._thread is not None and self._thread.is_alive():
            return True
        self._thread = None
        if self._control is not None:
            self._control.close()
        curve_marker().unlink(missing_ok=True)
        return False

    def _clean_up(self) -> None:
        if self._control is not None:
            self._control.close()
        self._hardware.set_automatic_fan()
        curve_marker().unlink(missing_ok=True)

    # Worker thread -----------------------------------------------------------

    def _run(self) -> None:
        try:
            if self._control is not None:
                self._hold(self._control)
        except (HardwareError, OSError):
            _logger.warning("The fan did not keep its fixed speed.", exc_info=True)
            self._give_back()

    def _give_back(self) -> None:
        try:
            self._hardware.set_automatic_fan()
        except HardwareError:
            _logger.warning("The fan could not be returned to automatic control.", exc_info=True)

    def _hold(self, control: PwmDuty | FirmwareDuty) -> None:
        rounds = round(CHECK_SECONDS / control.interval)
        for count in itertools.count():
            if self._stop.wait(control.interval) or not self._step(control, not count % rounds):
                return

    def _step(self, control: PwmDuty | FirmwareDuty, checking: bool) -> bool:
        """One write, sometimes with a heat check before it; False to end."""
        if checking and not self._check():
            return False
        if self._applied[0] == "hold":
            (control.verify if checking else control.write)(self._percent)
        return True

    def _check(self) -> bool:
        """Look at the heat; False when the fan was changed elsewhere."""
        signature = self._hardware.fan_signature()
        if signature != self._applied[1]:
            # The fan key or the desktop power menu was used: that choice wins. Only an
            # override that is still ours is undone.
            if signature[1] == self._applied[1][1]:
                self._hardware.set_automatic_fan()
            return False
        self._enter(self._wanted_mode())
        return True

    def _wanted_mode(self) -> str:
        temperature = self._hardware.temperature()
        if temperature is None:
            return "automatic"
        return "full" if self._guard.sample(temperature) else "hold"

    def _enter(self, mode: str) -> None:
        if mode == self._applied[0] and self.active:
            return
        if mode == "automatic":
            _logger.warning("CPU temperature is unreadable; the firmware controls the fan.")
        actions = {"automatic": self._hardware.set_automatic_fan, "full": self._hardware.set_full_fan}
        actions.get(mode, self._take)()
        self._applied = (mode, self._hardware.fan_signature())

    def _take(self) -> None:
        if self._control is not None:
            self._control.take()
