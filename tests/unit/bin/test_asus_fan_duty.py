"""Finding and driving the fan percentage control of a laptop."""

import importlib
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.shared import fake_laptop as nodes
from tests.shared.fake_acpi import DSDT, FakeFirmware
from tests.shared.fake_laptop import FakeLaptop

_BIN_DIR = Path(__file__).resolve().parents[3] / "bin"
if str(_BIN_DIR) not in sys.path:
    sys.path.insert(0, str(_BIN_DIR))

duty = importlib.import_module("asus_fan_duty")
hardware_module = importlib.import_module("asus_settings_hardware")
HardwareError = hardware_module.HardwareError
TABLE = "firmware/acpi/tables/DSDT"


class DutyTestCase(unittest.TestCase):
    """A laptop whose control is looked up afresh."""

    def setUp(self):
        """Build the laptop."""
        self.laptop = FakeLaptop(self)

    def find(self):
        """The control the product chooses."""
        return duty.find_duty_control(hardware_module.Hardware(str(self.laptop.sysfs)))


class TestKernelControl(DutyTestCase):
    """The driver's own percentage file."""

    def test_speed_is_taken_over_and_set(self):
        """Manual mode first, then the value."""
        self.laptop.write(nodes.FAN_DUTY, 90)
        control = self.find()
        self.assertIsInstance(control, duty.PwmDuty)
        control.open()
        control.take()
        control.verify(60)
        control.close()
        self.assertEqual((self.laptop.number(nodes.FAN_OVERRIDE), self.laptop.number(nodes.FAN_DUTY)), (1, 153))

    def test_no_control_without_a_way_back_to_automatic(self):
        """A percentage that cannot be undone is not offered."""
        self.laptop.write(nodes.FAN_DUTY, 90)
        self.laptop.remove(nodes.FAN_OVERRIDE)
        self.assertIsNone(self.find())


class TestFirmwareControl(DutyTestCase):
    """The ASUS methods behind the ACPI debugger."""

    def setUp(self):
        """Add the firmware."""
        super().setUp()
        self.firmware = FakeFirmware(self, self.laptop)

    def test_controller_is_found_by_reading_only(self):
        """Looking for the control never changes the fan."""
        self.assertIsInstance(self.find(), duty.FirmwareDuty)
        self.assertEqual(self.firmware.calls("ST83"), [["0"]])
        self.assertEqual(self.firmware.calls("ST84"), [])

    def test_duty_is_sent_as_a_decimal_number(self):
        """The debugger would read a hexadecimal number as zero."""
        self.laptop.write(nodes.FAN_OVERRIDE, 0)
        control = self.find()
        control.open()
        self.addCleanup(control.close)
        control.take()
        control.verify(70)
        self.assertEqual(self.firmware.duty, 178)
        self.assertEqual(self.laptop.number(nodes.FAN_OVERRIDE), 2)
        self.assertIn(["0", "178"], self.firmware.calls("ST84"))

    def test_ignored_duty_is_an_error(self):
        """Reading back tells an accepted value from a lost one."""
        control = self.find()
        control.open()
        self.addCleanup(control.close)
        self.firmware.fault = "deaf"
        with self.assertRaisesRegex(HardwareError, "did not keep"):
            control.verify(70)

    def test_other_firmware_is_left_alone(self):
        """A method that only shares the name is never called."""
        table = self.laptop.sysfs / TABLE
        table.write_bytes(DSDT.replace(b"p\x0a\x84EDA1", b"p\x0a\x77EDA1"))
        self.assertIsNone(self.find())
        table.unlink()
        self.assertIsNone(self.find())
        self.assertEqual(self.firmware.commands, [])

    def test_unknown_controller_is_not_used(self):
        """Every controller is asked; none answers."""
        self.laptop.write("bus/acpi/devices/PNP0C09:01/path", r"\_SB_.OTHR")
        self.assertIsNone(self.find())
        self.assertEqual(len(self.firmware.commands), 2)

    def test_silent_debugger_does_not_block(self):
        """A kernel that never answers only costs a moment."""
        self.firmware.fault = "silent"
        with patch.object(duty, "ANSWER_SECONDS", 0.05):
            self.assertIsNone(self.find())

    def test_lost_debugger_is_an_error(self):
        """Closed on this side, or hung up by the other."""
        control = self.find()
        with self.assertRaisesRegex(HardwareError, "closed"):
            control.read()
        control.open()
        self.addCleanup(control.close)
        self.firmware.close()
        with self.assertRaisesRegex(HardwareError, "failed"):
            control.read()

    def test_end_of_file_is_an_error(self):
        """An interface that ends instead of answering."""
        plain = self.laptop.root / "empty"
        plain.touch()
        with (
            patch.object(duty.select, "select", return_value=([0], [], [])),
            self.assertRaisesRegex(HardwareError, "not available"),
        ):
            duty.AcpiDebugger(plain).open()

    def test_missing_permission_hides_the_control(self):
        """A locked-down kernel refuses to open the debugger."""
        with patch.object(os, "open", side_effect=PermissionError("locked down")):
            self.assertIsNone(self.find())


if __name__ == "__main__":
    unittest.main()
