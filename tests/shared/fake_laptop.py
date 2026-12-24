"""A temporary sysfs tree shaped like the ZenBook Pro Duo's."""

import shutil
import tempfile
import time
from pathlib import Path

NODES = {
    "class/hwmon/hwmon3/name": "coretemp",
    "class/hwmon/hwmon3/temp1_input": 50000,
    "class/hwmon/hwmon7/name": "asus",
    "class/hwmon/hwmon7/fan1_input": 2400,
    "class/hwmon/hwmon7/pwm1_enable": 2,
    "devices/platform/asus-nb-wmi/throttle_thermal_policy": 0,
    "class/power_supply/BAT0/charge_control_end_threshold": 80,
    "class/power_supply/BAT0/capacity": 71,
    "class/power_supply/BAT0/status": "Discharging",
    "class/power_supply/BAT0/energy_full": 88000000,
    "class/power_supply/BAT0/energy_full_design": 92000000,
    "class/power_supply/BAT0/cycle_count": 137,
    "class/leds/asus::kbd_backlight/brightness": 1,
    "class/leds/asus::kbd_backlight/max_brightness": 3,
    "class/backlight/asus_screenpad/brightness": 128,
    "class/backlight/asus_screenpad/max_brightness": 255,
}
TEMPERATURE = "class/hwmon/hwmon3/temp1_input"
FAN_OVERRIDE = "class/hwmon/hwmon7/pwm1_enable"
FAN_PROFILE = "devices/platform/asus-nb-wmi/throttle_thermal_policy"
BATTERY_LIMIT = "class/power_supply/BAT0/charge_control_end_threshold"
KEYBOARD = "class/leds/asus::kbd_backlight/brightness"
SCREENPAD = "class/backlight/asus_screenpad/brightness"


class FakeLaptop:
    """Files the product reads and writes instead of real hardware."""

    def __init__(self, test_case):
        self.root = Path(tempfile.mkdtemp())
        test_case.addCleanup(shutil.rmtree, self.root)
        self.sysfs = self.root / "sys"
        self.state = self.root / "state"
        self.run = self.root / "run"
        for name, value in NODES.items():
            self.write(name, value)
        self._stub_power_profiles()

    def write(self, name, value):
        """Change one node, as the kernel would."""
        path = self.sysfs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        # Real nodes are never empty; a plain file is while it is rewritten, so swap it in.
        new = path.with_name(f".{path.name}.new")
        new.write_text(f"{value}\n", encoding="utf-8")
        if path.exists():
            shutil.copymode(path, new)
        new.replace(path)

    def read(self, name):
        """Current text of one node, waiting out a rewrite by the service."""
        for _ in range(100):
            text = (self.sysfs / name).read_text(encoding="utf-8").strip()
            if text:
                return text
            time.sleep(0.005)
        return ""

    def number(self, name):
        """Current integer in one node."""
        return int(self.read(name))

    def remove(self, name):
        """Take a control away, as on a model without it."""
        (self.sysfs / name).unlink()

    def set_temperature(self, degrees):
        """Set the CPU temperature in °C."""
        self.write(TEMPERATURE, degrees * 1000)

    def _stub_power_profiles(self):
        # The real tool would change the profile of the computer running the tests.
        tool = self.root / "tools" / "powerprofilesctl"
        tool.parent.mkdir()
        tool.write_text(f'#!/bin/sh\necho "$*" >> "{self.profile_log}"\n', encoding="utf-8")
        tool.chmod(0o755)

    @property
    def profile_log(self):
        """Requests received by the stand-in for power-profiles-daemon."""
        return self.root / "powerprofilesctl.log"

    @property
    def environment(self):
        """Overrides that point the product at this laptop only."""
        return {
            "PATH": f"{self.root / 'tools'}:/usr/bin:/bin",
            "ASUS_SETTINGS_SYSFS_ROOT": str(self.sysfs),
            "ASUS_SETTINGS_STATE_DIR": str(self.state),
            "ASUS_SETTINGS_RUNTIME_DIR": str(self.run),
            "ASUS_TELEMETRY_STATE_DIR": str(self.state),
            "ASUS_TELEMETRY_ENABLED": "0",
            "SYS_CLASS_ROOT": str(self.sysfs / "class"),
            "ASUS_SCREENPAD_NODE": str(self.sysfs / SCREENPAD),
            "STATE_DIR": str(self.state),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
