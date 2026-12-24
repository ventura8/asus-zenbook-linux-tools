"""Stepped fan curve: pure decision logic without hardware access.

A curve maps cooling levels to the CPU temperature that starts them. The
firmware exposes no fan percentage, so a "curve" is a staircase through the
levels it does expose.
"""

from __future__ import annotations

import itertools
from collections.abc import Mapping

LEVELS = ("quiet", "balanced", "performance", "full")
DEFAULT_CURVE = {"quiet": 0, "balanced": 60, "full": 85}

MIN_START = 40
MAX_START = 95
MIN_GAP = 5
HYSTERESIS = 4
HOLD_SECONDS = 10.0
FORCE_FULL_AT = 95


class CurveError(ValueError):
    """The requested curve is not one the controller can follow safely."""


def _checked_level(level: object, start: object) -> int:
    if level not in LEVELS:
        raise CurveError("unknown cooling level")
    if isinstance(start, bool) or not isinstance(start, int):
        raise CurveError("start temperatures must be whole degrees")
    return start


def _check_starts(starts: list[int]) -> None:
    for start in starts:
        if not MIN_START <= start <= MAX_START:
            raise CurveError(f"start temperatures must be {MIN_START}-{MAX_START} °C")
    for lower, upper in itertools.pairwise(starts):
        if upper - lower < MIN_GAP:
            raise CurveError(f"steps must be at least {MIN_GAP} °C apart")


def validate_curve(raw: Mapping[str, int]) -> dict[str, int]:
    """Return a normalized curve in level order, or raise CurveError.

    The lowest enabled level always applies from 0 °C, whatever was sent.
    """
    checked = {level: _checked_level(level, start) for level, start in raw.items()}
    if len(checked) < 2:
        raise CurveError("a curve needs at least two levels")
    lowest, *ordered = sorted(checked, key=LEVELS.index)
    _check_starts([checked[level] for level in ordered])
    return {lowest: 0} | {level: checked[level] for level in ordered}


class CurveController:
    """Choose a level for each temperature sample.

    Stepping up needs two samples in a row, because processor temperature spikes
    for a moment on every burst of work; FORCE_FULL_AT skips that wait. Stepping
    down waits until the temperature is HYSTERESIS below the step and has stayed
    there for HOLD_SECONDS, so the fan does not hunt around a boundary.
    """

    def __init__(self, curve: Mapping[str, int]) -> None:
        self.curve = validate_curve(curve)
        self.level: str | None = None
        self._cool_since: float | None = None
        self._previous: float | None = None

    def reset(self) -> None:
        """Forget earlier samples, so the next one decides afresh."""
        self.level = None
        self._cool_since = None
        self._previous = None

    def _sustained(self, temperature: float) -> float:
        """The lower of the last two samples, unless this one is critical."""
        previous, self._previous = self._previous, temperature
        if previous is None or temperature >= FORCE_FULL_AT:
            return temperature
        return min(previous, temperature)

    def _target(self, temperature: float) -> str:
        if temperature >= FORCE_FULL_AT:
            return "full"
        target = next(iter(self.curve))
        for level, start in self.curve.items():
            if temperature >= start:
                target = level
        return target

    def _step_down(self, temperature: float, now: float) -> None:
        target = self._target(temperature + HYSTERESIS)
        if LEVELS.index(target) >= LEVELS.index(self.level or "quiet"):
            self._cool_since = None
            return
        if self._cool_since is None:
            self._cool_since = now
        if now - self._cool_since >= HOLD_SECONDS:
            self.level = target
            self._cool_since = None

    def decide(self, temperature: float, now: float) -> str:
        """Return the level for this sample; ``now`` is a monotonic time."""
        target = self._target(self._sustained(temperature))
        if self.level is None or LEVELS.index(target) > LEVELS.index(self.level):
            self.level = target
            self._cool_since = None
        else:
            self._step_down(temperature, now)
        return self.level
