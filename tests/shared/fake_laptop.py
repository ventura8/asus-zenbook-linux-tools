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
FAN_DUTY = "class/hwmon/hwmon7/pwm1"
FAN_PROFILE = "devices/platform/asus-nb-wmi/throttle_thermal_policy"
BATTERY_LIMIT = "class/power_supply/BAT0/charge_control_end_threshold"
KEYBOARD = "class/leds/asus::kbd_backlight/brightness"
SCREENPAD = "class/backlight/asus_screenpad/brightness"

INTEL_CARD = "devices/pci0000:00/0000:00:02.0"
NVIDIA_CARD = "devices/pci0000:00/0000:01:00.0"
INTEL_IDLE = f"{INTEL_CARD}/drm/card1/gt/gt0/rc6_residency_ms"
PROCESSOR_ENERGY = "class/powercap/intel-rapl:0/energy_uj"
PROCESSOR_NODES = {
    "../proc/cpuinfo": "processor\t: 0\nmodel name\t: 11th Gen Intel(R) Core(TM) i9-11900H @ 2.50GHz",
    "../proc/stat": "cpu  100 0 100 700 100 0 0 0 50 0\ncpu0 1 2 3",
    "../proc/meminfo": "MemTotal:       32017468 kB\nMemAvailable:   20000000 kB",
    "devices/system/cpu/cpufreq/policy0/scaling_cur_freq": 4000000,
    "devices/system/cpu/cpufreq/policy1/scaling_cur_freq": 2000000,
    "class/powercap/intel-rapl:0/name": "package-0",
    PROCESSOR_ENERGY: 1000000,
}
GRAPHICS_ENERGY = "class/powercap/intel-rapl:0:1/energy_uj"
GRAPHICS_NODES = {
    f"{INTEL_CARD}/vendor": "0x8086",
    f"{INTEL_CARD}/power/runtime_status": "active",
    INTEL_IDLE: 5000,
    f"{INTEL_CARD}/drm/card1/gt/gt0/rps_act_freq_mhz": 0,
    f"{INTEL_CARD}/drm/card1/gt/gt0/rps_cur_freq_mhz": 350,
    f"{NVIDIA_CARD}/vendor": "0x10de",
    f"{NVIDIA_CARD}/power/runtime_status": "active",
    "class/powercap/intel-rapl:0:0/name": "core",
    "class/powercap/intel-rapl:0:1/name": "uncore",
    GRAPHICS_ENERGY: 1000000,
}
NVIDIA_ANSWER = "55.34, 7, 210, 14.66, 512, 8192"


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

    def add_processor(self):
        """Describe the processor and memory, as /proc and /sys do."""
        for name, value in PROCESSOR_NODES.items():
            self.write(name, value)

    def add_card(self, number, device):
        """List a graphics device below /sys/class/drm, as its driver does."""
        card = self.sysfs / device / "drm" / f"card{number}"
        card.mkdir(parents=True, exist_ok=True)
        (card / "device").symlink_to(self.sysfs / device)
        listed = self.sysfs / "class" / "drm" / card.name
        listed.parent.mkdir(exist_ok=True)
        listed.symlink_to(card)

    def add_graphics_cards(self):
        """Intel graphics in the processor and a separate NVIDIA card."""
        for name, value in GRAPHICS_NODES.items():
            self.write(name, value)
        self.add_card(0, NVIDIA_CARD)
        self.add_card(1, INTEL_CARD)
        self.write("bus/pci/drivers/nvidia/bind", "")
        (self.sysfs / NVIDIA_CARD / "driver").symlink_to(self.sysfs / "bus/pci/drivers/nvidia")
        self.write("../run/udev/data/+pci:0000:00:02.0", "E:ID_MODEL_FROM_DATABASE=TigerLake-H GT1 [UHD Graphics]")
        self.write_nvidia("information", "Model: \t\t NVIDIA GeForce RTX 3080 Laptop GPU")
        self.answer_nvidia(NVIDIA_ANSWER)

    def write_nvidia(self, name, text):
        """Change one file of the NVIDIA driver below /proc."""
        self.write(f"../proc/driver/nvidia/gpus/0000:01:00.0/{name}", text)

    def answer_nvidia(self, answer, before=":"):
        """Let nvidia-smi print one line, after an optional shell command."""
        self._add_tool("nvidia-smi", f'echo "$*" >> "{self.nvidia_log}"\n{before}\necho "{answer}"')

    @property
    def nvidia_log(self):
        """Questions received by the stand-in for nvidia-smi."""
        return self.root / "nvidia-smi.log"

    def sleep_nvidia(self):
        """Power the NVIDIA card down, as the kernel does when nothing uses it."""
        self.write(f"{NVIDIA_CARD}/power/runtime_status", "suspended")

    def _add_tool(self, name, script):
        tool = self.root / "tools" / name
        tool.parent.mkdir(exist_ok=True)
        tool.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
        tool.chmod(0o755)

    def _stub_power_profiles(self):
        # The real tool would change the profile of the computer running the tests.
        self._add_tool("powerprofilesctl", f'echo "$*" >> "{self.profile_log}"')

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
