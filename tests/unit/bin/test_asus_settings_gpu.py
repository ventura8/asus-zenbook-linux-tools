"""Graphics card readings on a temporary sysfs tree."""

import importlib
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.shared import fake_laptop as nodes
from tests.shared.fake_laptop import FakeLaptop

_BIN_DIR = Path(__file__).resolve().parents[3] / "bin"
if str(_BIN_DIR) not in sys.path:
    sys.path.insert(0, str(_BIN_DIR))

gpu = importlib.import_module("asus_settings_gpu")
hardware_module = importlib.import_module("asus_settings_hardware")

AMD_CARD = "devices/pci0000:00/0000:04:00.0"


class GraphicsTestCase(unittest.TestCase):
    """A real monitor with a controllable clock."""

    def setUp(self):
        """Build a laptop without graphics cards."""
        self.laptop = FakeLaptop(self)
        environment = patch.dict(os.environ, self.laptop.environment)
        environment.start()
        self.addCleanup(environment.stop)
        # Slow test computers may need longer than the service is willing to wait.
        patience = patch.object(gpu, "ANSWER_SECONDS", 10)
        patience.start()
        self.addCleanup(patience.stop)
        self.now = 1000.0
        self.monitor = gpu.GraphicsMonitor(hardware_module.Hardware(), lambda: self.now)

    def questions(self):
        """How often nvidia-smi was run."""
        log = self.laptop.nvidia_log
        return len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0


class TestZenBookCards(GraphicsTestCase):
    """Intel graphics in the processor and a separate NVIDIA card."""

    def setUp(self):
        """Add both cards."""
        super().setUp()
        self.laptop.add_graphics_cards()

    def test_nvidia_readings(self):
        """Everything comes from one question about that card only."""
        self.assertEqual(
            self.monitor.readings()[1],
            {
                "name": "NVIDIA GeForce RTX 3080",
                "asleep": False,
                "temperature": 55.34,
                "load": 7,
                "clock": 210,
                "power": 14.66,
                "memory_used": 512,
                "memory_total": 8192,
            },
        )
        self.assertIn("--id=0000:01:00.0", self.laptop.nvidia_log.read_text(encoding="utf-8"))

    def test_intel_load_and_power_need_two_samples(self):
        """Counters become rates; the temperature is the processor's."""
        intel = self.monitor.readings()[0]
        self.assertEqual(intel, {"name": "Intel UHD Graphics", "asleep": False, "clock": 350, "temperature": 50.0, "shared_sensor": True})
        self.now += 2
        self.laptop.write(nodes.INTEL_IDLE, 6500)
        self.laptop.write(nodes.GRAPHICS_ENERGY, 4000000)
        intel = self.monitor.readings()[0]
        self.assertEqual((intel["load"], intel["power"]), (25, 1.5))
        self.now += 2
        self.laptop.write(nodes.GRAPHICS_ENERGY, 10)
        self.assertNotIn("power", self.monitor.readings()[0])

    def test_sleeping_card_is_not_woken(self):
        """Only its name is shown and nvidia-smi is not run."""
        self.laptop.sleep_nvidia()
        self.assertEqual(self.monitor.readings()[1], {"name": "NVIDIA GeForce RTX 3080", "asleep": True})
        self.assertEqual(self.questions(), 0)

    def test_idle_card_gets_time_to_fall_asleep(self):
        """Without load the last answer is kept for a while; with load it is live."""
        self.laptop.write_nvidia("power", "Runtime D3 status:          Enabled (fine-grained)")
        self.laptop.answer_nvidia("40, 0, 210, 9.5, 11, 8192")
        for _ in range(3):
            self.assertEqual(self.monitor.readings()[1]["temperature"], 40)
            self.now += 5
        self.assertEqual(self.questions(), 1)
        self.laptop.answer_nvidia("61, 80, 1500, 70, 900, 8192")
        self.now += 5
        for asked in (2, 3):
            self.assertEqual(self.monitor.readings()[1]["temperature"], 61)
            self.assertEqual(self.questions(), asked)

    def test_card_that_cannot_sleep_stays_live(self):
        """An idle card is asked every time when the driver keeps it powered."""
        self.laptop.write_nvidia("power", "Runtime D3 status:          Not supported")
        self.laptop.answer_nvidia("40, 0, 210, 9.5, 11, 8192")
        self.monitor.readings()
        self.monitor.readings()
        self.assertEqual(self.questions(), 2)

    def test_missing_answers_leave_the_name(self):
        """A failing, odd or absent nvidia-smi and sensors it does not have."""
        self.laptop.answer_nvidia("[N/A], 7, 210, [N/A], 512, 8192")
        self.assertNotIn("temperature", self.monitor.readings()[1])
        bare = {"name": "NVIDIA GeForce RTX 3080", "asleep": False}
        for answer, before in (("no devices", ":"), ("", "exit 9")):
            self.laptop.answer_nvidia(answer, before)
            self.assertEqual(self.monitor.readings()[1], bare)
        with patch.object(gpu.shutil, "which", return_value=None):
            self.assertEqual(self.monitor.readings()[1], bare)

    def test_a_hanging_driver_does_not_hold_the_caller(self):
        """The fan curve shares the caller's thread, so old answers win, then none."""
        self.assertEqual(len(self.monitor.readings()), 2)
        release = self.laptop.root / "release"
        self.laptop.answer_nvidia("70, 7, 210, 9, 1, 2", f'while [ ! -e "{release}" ]; do sleep 0.02; done')
        with patch.object(gpu, "ANSWER_SECONDS", 0.01):
            self.assertEqual(self.monitor.readings()[1]["temperature"], 55.34)
            self.now += 11
            self.assertEqual(self.monitor.readings(), [])
        release.touch()
        self.assertEqual(self.monitor.readings()[1]["temperature"], 70)


class TestOtherCards(GraphicsTestCase):
    """AMD, newer Intel and unknown hardware."""

    def _add_amd(self):
        for name, value in {
            "vendor": "0x1002",
            "power/control": "auto",
            "gpu_busy_percent": 12,
            "hwmon/hwmon9/temp1_input": 47000,
            "hwmon/hwmon9/freq1_input": 800000000,
            "hwmon/hwmon9/power1_average": 6500000,
            "mem_info_vram_used": 268435456,
            "mem_info_vram_total": 536870912,
        }.items():
            self.laptop.write(f"{AMD_CARD}/{name}", value)
        self.laptop.add_card(0, AMD_CARD)

    def test_amd_readings(self):
        """The amdgpu driver offers everything in sysfs."""
        self._add_amd()
        (card,) = self.monitor.readings()
        self.assertEqual((card["name"], card["temperature"], card["load"]), ("AMD Radeon Graphics", 47.0, 12))
        self.assertEqual((card["clock"], card["power"], card["memory_used"], card["memory_total"]), (800, 6.5, 256, 512))
        self.laptop.write("../run/udev/data/+pci:0000:04:00.0", "E:ID_MODEL_FROM_DATABASE=Cezanne [Radeon Vega Series / Radeon Mobile]")
        self.assertEqual(self.monitor.readings()[0]["name"], "AMD Radeon Vega Series")

    def test_separate_intel_card_has_its_own_sensor(self):
        """The xe driver keeps its files elsewhere."""
        device = "devices/pci0000:00/0000:03:00.0"
        self.laptop.write(f"{device}/vendor", "0x8086")
        self.laptop.write(f"{device}/hwmon/hwmon4/temp1_input", 44000)
        self.laptop.write(f"{device}/tile0/gt0/freq0/act_freq", 1200)
        self.laptop.add_card(2, device)
        self.assertEqual(self.monitor.readings(), [{"name": "Intel Graphics", "asleep": False, "clock": 1200, "temperature": 44.0}])

    def test_virtual_displays_are_left_out(self):
        """Neither unknown vendors nor connectors are cards."""
        self.laptop.write("devices/virtual/vendor", "0x1234")
        self.laptop.add_card(0, "devices/virtual")
        self.laptop.write("class/drm/card0-eDP-1/status", "connected")
        self.assertEqual(self.monitor.readings(), [])


if __name__ == "__main__":
    unittest.main()
