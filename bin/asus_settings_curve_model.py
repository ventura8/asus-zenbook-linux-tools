"""Editing rules for the stepped fan curve, independent of the widgets."""

from asus_fan_curve import DEFAULT_CURVE, LEVELS, MAX_START, MIN_GAP, MIN_START

SUGGESTED_STARTS = {"quiet": MIN_START, "balanced": 60, "performance": 75, "full": 85}


class CurveModel:
    """Keep every edit valid, so the service never has to refuse one."""

    def __init__(self, curve: dict[str, int] | None = None, available: tuple[str, ...] = LEVELS) -> None:
        self.available = [level for level in LEVELS if level in available]
        self._starts = dict(SUGGESTED_STARTS)
        self.enabled: list[str] = []
        self.load(curve or DEFAULT_CURVE)

    def load(self, curve: dict[str, int]) -> None:
        """Replace the edited curve."""
        self.enabled = [level for level in self.available if level in curve]
        self._starts.update({level: curve[level] for level in self.enabled[1:]})

    def curve(self) -> dict[str, int]:
        """The curve as the service expects it."""
        return {level: self.start(level) for level in self.enabled}

    def start(self, level: str) -> int:
        """Where a level begins; the lowest enabled one begins at 0."""
        return 0 if self.is_lowest(level) else self._starts[level]

    def is_lowest(self, level: str) -> bool:
        """Whether this level applies from the bottom of the range."""
        return bool(self.enabled) and level == self.enabled[0]

    def can_disable(self, level: str) -> bool:
        """At least two levels must stay enabled."""
        return level in self.enabled and len(self.enabled) > 2

    def limits(self, level: str) -> tuple[int, int]:
        """Allowed start range between the neighbouring steps."""
        index = self.enabled.index(level)
        below = self.start(self.enabled[index - 1]) + MIN_GAP if index > 0 else 0
        above = MAX_START
        if index + 1 < len(self.enabled):
            above = self.start(self.enabled[index + 1]) - MIN_GAP
        return max(MIN_START, below), above

    def move(self, level: str, start: float) -> None:
        """Move a step as far as its neighbours allow."""
        low, high = self.limits(level)
        self._starts[level] = min(max(round(start), low), high)

    def set_enabled(self, level: str, enabled: bool) -> None:
        """Switch a step on or off and make room where needed."""
        if not enabled and not self.can_disable(level):
            return
        chosen = set(self.enabled) - {level} | ({level} if enabled else set())
        self.enabled = [name for name in self.available if name in chosen]
        self._make_room()

    def _make_room(self) -> None:
        steps = self.enabled[1:]
        lowest = MIN_START
        for level in steps:
            self._starts[level] = max(self._starts[level], lowest)
            lowest = self._starts[level] + MIN_GAP
        highest = MAX_START
        for level in reversed(steps):
            self._starts[level] = min(self._starts[level], highest)
            highest = self._starts[level] - MIN_GAP
