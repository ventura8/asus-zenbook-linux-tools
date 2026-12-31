"""Saved settings for the ZenBook settings service, written atomically."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from asus_fan_curve import DEFAULT_CURVE, CurveError, validate_curve
from asus_fan_duty import MAX_PERCENT, MIN_PERCENT

_logger = logging.getLogger("asus_settings_store")

STATE_DIR = "/var/lib/asus-zenbook-linux-tools"
STATE_FILE = "settings.json"
KEYBOARD_TIMEOUTS = (0, 30, 60, 300)
DEFAULT_FAN_PERCENT = 60


@dataclass
class SavedSettings:
    """Everything the service restores after a restart."""

    curve: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_CURVE))
    curve_enabled: bool = False
    battery_limit: int | None = None
    full_charge_until: float | None = None
    keyboard_timeout: int = 0
    fan_percent: int = DEFAULT_FAN_PERCENT
    fan_percent_enabled: bool = False


def _read_curve(raw: object) -> dict[str, int]:
    if not isinstance(raw, dict):
        return dict(DEFAULT_CURVE)
    try:
        return validate_curve(raw)
    except CurveError:
        return dict(DEFAULT_CURVE)


def _read_limit(raw: object) -> int | None:
    # Any plausible limit: a full charge must return to whatever was set before.
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return raw if 20 <= raw <= 100 else None


def _read_percent(raw: object) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        return DEFAULT_FAN_PERCENT
    return raw if MIN_PERCENT <= raw <= MAX_PERCENT else DEFAULT_FAN_PERCENT


def _read_deadline(raw: object) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return float(raw)


_READERS: dict[str, Callable[[object], object]] = {
    "curve": _read_curve,
    "curve_enabled": lambda raw: raw is True,
    "battery_limit": _read_limit,
    "full_charge_until": _read_deadline,
    "keyboard_timeout": lambda raw: raw if raw in KEYBOARD_TIMEOUTS else 0,
    "fan_percent": _read_percent,
    "fan_percent_enabled": lambda raw: raw is True,
}


class SettingsStore:
    """Load and save one JSON file; damaged content falls back to defaults."""

    def __init__(self, directory: str | None = None) -> None:
        root = directory or os.environ.get("ASUS_SETTINGS_STATE_DIR") or STATE_DIR
        self.path = Path(root) / STATE_FILE

    def _read_raw(self) -> dict[str, object]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            _logger.warning("Saved settings are unreadable; using defaults.")
            return {}
        return raw if isinstance(raw, dict) else {}

    def load(self) -> SavedSettings:
        """Read saved settings, validating every field separately."""
        raw = self._read_raw()
        known = {name: reader(raw.get(name)) for name, reader in _READERS.items()}
        return SavedSettings(**known)

    def save(self, settings: SavedSettings) -> None:
        """Replace the file atomically; raises OSError on failure."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=".settings-")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(asdict(settings), stream, indent=2, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        except OSError:
            Path(temporary).unlink(missing_ok=True)
            raise
