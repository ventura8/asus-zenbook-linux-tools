"""Processor readings on a temporary sysfs and procfs tree."""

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

cpu = importlib.import_module("asus_settings_cpu")
hardware_module = importlib.import_module("asus_settings_hardware")


class TestProcessorReadings(unittest.TestCase):
    """A real monitor with a controllable clock."""

    def setUp(self):
        """Build a laptop with a processor."""
        self.laptop = FakeLaptop(self)
        environment = patch.dict(os.environ, self.laptop.environment)
        environment.start()
        self.addCleanup(environment.stop)
        self.laptop.add_processor()
        self.now = 1000.0
        self.monitor = cpu.ProcessorMonitor(hardware_module.Hardware(), lambda: self.now)

    def test_load_and_power_need_two_samples(self):
        """The first answer has only what is true at that moment."""
        fixed = {"name": "11th Gen Intel Core i9-11900H", "clock": 3000, "memory_used": 11735, "memory_total": 31267}
        self.assertEqual(self.monitor.reading(), fixed)
        self.now += 2
        self.laptop.write("../proc/stat", "cpu  150 0 150 950 150 0 0 0 90 0")
        self.laptop.write(nodes.PROCESSOR_ENERGY, 91000000)
        self.assertEqual(self.monitor.reading(), {**fixed, "load": 25, "power": 45.0})

    def test_names_lose_marks_and_clocks(self):
        """Only the product remains."""
        for full, short in (
            ("Intel(R) Core(TM) Ultra 9 285H", "Intel Core Ultra 9 285H"),
            ("AMD Ryzen 9 5900HX with Radeon Graphics", "AMD Ryzen 9 5900HX"),
            ("AMD Ryzen AI 9 HX 370 w/ Radeon 890M", "AMD Ryzen AI 9 HX 370"),
            ("Intel(R) Core(TM) i7-8565U CPU @ 1.80GHz", "Intel Core i7-8565U"),
            ("AMD Ryzen 7 5800H 8-Core Processor", "AMD Ryzen 7 5800H"),
        ):
            self.laptop.write("../proc/cpuinfo", f"model name\t: {full}")
            self.assertEqual(self.monitor.reading()["name"], short)

    def test_unknown_values_are_absent(self):
        """Nothing is guessed when the kernel does not say."""
        for name in nodes.PROCESSOR_NODES:
            self.laptop.remove(name)
        self.monitor.reading()
        self.assertEqual(self.monitor.reading(), {})


if __name__ == "__main__":
    unittest.main()
