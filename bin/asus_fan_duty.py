"""Ways to give the processor fan a fixed percentage.

Two controls are known. ``PwmDuty`` is the kernel's own ``pwm1`` file.
``FirmwareDuty`` calls the ASUS firmware methods ST83 (read) and ST84 (write)
through the kernel's ACPI debugger, for laptops whose driver has no ``pwm1``.
``find_duty_control`` returns the one this laptop has, or None.
"""

from __future__ import annotations

import os
import re
import select
import time
from pathlib import Path

from asus_settings_hardware import Hardware, HardwareError, read_int, read_text, write_verified

MIN_PERCENT = 30
MAX_PERCENT = 100
PWM_MANUAL = 1
MAX_DUTY = 255
ANSWER_SECONDS = 2.0
WRITE_ATTEMPTS = 3

# The compiled methods, byte for byte: mailbox commands 0x83 and 0x84 with the fan
# number and the duty. A method that only shares the name could do anything.
_READ_METHOD = re.compile(rb"\x14..?ST83[\x01\x09].{0,40}?\x70\x0a\x83EDA1\x70\x68EDA2ECAC\x70EDA1\x60", re.DOTALL)
_WRITE_METHOD = re.compile(rb"\x14..?ST84[\x02\x0a].{0,40}?\x70\x0a\x84EDA1\x70\x68EDA2\x70\x69EDA3ECAC", re.DOTALL)
_INTEGER = re.compile(rb"\[Integer\] = ([0-9A-F]+)")
_PROMPT = re.compile(rb"(?:^|\n)- $")


def duty_of(percent: int) -> int:
    """The 0-255 value for a percentage."""
    return round(percent * MAX_DUTY / 100)


class PwmDuty:
    """The driver keeps the value by itself; it is only written again to be sure."""

    interval = 1.0

    def __init__(self, hardware: Hardware) -> None:
        self._hardware = hardware

    def open(self) -> None:
        """Nothing to prepare."""

    def close(self) -> None:
        """Nothing to release."""

    def take(self) -> None:
        """Tell the driver that the speed is set by hand from now on."""
        write_verified(self._hardware.fan_file("pwm1_enable"), PWM_MANUAL)

    def write(self, percent: int) -> None:
        """Set the speed."""
        write_verified(self._hardware.fan_file("pwm1"), duty_of(percent))

    verify = write


class AcpiDebugger:
    """One conversation with the kernel's ACPI debugger; only one can be open."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._descriptor: int | None = None

    def open(self) -> None:
        """Start the debugger and wait until it listens."""
        try:
            self._descriptor = os.open(self._path, os.O_RDWR | os.O_NONBLOCK | os.O_NOCTTY)
            self._answer(self._descriptor)
        except OSError as error:
            self.close()
            raise HardwareError("the firmware interface is not available") from error

    def close(self) -> None:
        """End the conversation."""
        descriptor, self._descriptor = self._descriptor, None
        if descriptor is not None:
            os.close(descriptor)

    def evaluate(self, method: str, *arguments: int) -> int:
        """Call one method and return its integer result."""
        if self._descriptor is None:
            raise HardwareError("the firmware interface is closed")
        # The debugger reads plain digits as decimal numbers.
        command = " ".join(["evaluate", method, *(str(argument) for argument in arguments)])
        try:
            os.write(self._descriptor, f"{command}\n".encode("ascii"))
            answer = self._answer(self._descriptor)
        except OSError as error:
            raise HardwareError("the firmware interface failed") from error
        found = _INTEGER.search(answer)
        if found is None:
            raise HardwareError("the firmware did not answer the request")
        return int(found[1], 16)

    @staticmethod
    def _answer(descriptor: int) -> bytes:
        """Everything up to the next prompt."""
        text, deadline = b"", time.monotonic() + ANSWER_SECONDS
        while not _PROMPT.search(text):
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([descriptor], [], [], left)[0]:
                raise TimeoutError("no answer")
            chunk = os.read(descriptor, 4096)
            if not chunk:
                raise ConnectionError("closed")
            text += chunk
        return text


class FirmwareDuty:
    """The firmware puts in its own speed once a second, so keep writing.

    Full speed stays switched on meanwhile, which makes that speed 100%. In automatic
    mode it can be 0, and the UX582HS fan cuts out when it sees that for 0.03 seconds.
    It also means that a program that hangs leaves full speed behind, not a slow fan.
    Ten writes a second hold within 100 RPM and cost about 1.4% of processor time,
    because each call pauses the processor.
    """

    interval = 0.1

    def __init__(self, hardware: Hardware, debugger: AcpiDebugger, controller: str) -> None:
        self._hardware = hardware
        self._debugger = debugger
        self._controller = controller

    def open(self) -> None:
        """Reserve the debugger."""
        self._debugger.open()

    def close(self) -> None:
        """Let others use the debugger again."""
        self._debugger.close()

    def take(self) -> None:
        """Make the firmware's own steps go up instead of down to zero."""
        self._hardware.set_full_fan()

    def read(self) -> int:
        """Current duty of the processor fan."""
        return self._debugger.evaluate(f"{self._controller}.ST83", 0)

    def write(self, percent: int) -> None:
        """Set the speed until the firmware's next step, up to a second away."""
        self._debugger.evaluate(f"{self._controller}.ST84", 0, duty_of(percent))

    def verify(self, percent: int) -> None:
        """Set the speed and read it back.

        The firmware may step in between the two calls, so one miss is no failure.
        """
        for _attempt in range(WRITE_ATTEMPTS):
            self.write(percent)
            if self.read() == duty_of(percent):
                return
        raise HardwareError("the firmware did not keep the fan speed")


def _has_duty_methods(tables: Path) -> bool:
    try:
        code = (tables / "DSDT").read_bytes()
    except OSError:
        return False
    return bool(_READ_METHOD.search(code) and _WRITE_METHOD.search(code))


def _controllers(devices: Path) -> list[str]:
    """ACPI paths of the embedded controllers, without the padding of short names."""
    paths = (read_text(node / "path") for node in sorted(devices.glob("PNP0C09:*")))
    return [re.sub(r"_+(?=\.|$)", "", path) for path in paths if path]


def _answers(control: FirmwareDuty) -> bool:
    """Ask for the current duty, which changes nothing."""
    try:
        control.open()
        return 0 <= control.read() <= MAX_DUTY
    except HardwareError:
        return False
    finally:
        control.close()


def _firmware_duty(hardware: Hardware) -> FirmwareDuty | None:
    root = hardware.sysfs_root
    debugger = root / "kernel" / "debug" / "acpi" / "acpidbg"
    if not debugger.exists() or not _has_duty_methods(root / "firmware" / "acpi" / "tables"):
        return None
    for path in _controllers(root / "bus" / "acpi" / "devices"):
        control = FirmwareDuty(hardware, AcpiDebugger(debugger), path)
        if _answers(control):
            return control
    return None


def find_duty_control(hardware: Hardware) -> PwmDuty | FirmwareDuty | None:
    """The percentage control of this laptop, preferring the kernel's own."""
    # Without the override there is no way to full speed or back to automatic.
    if hardware.fan_file("pwm1_enable") is None:
        return None
    if read_int(hardware.fan_file("pwm1")) is not None:
        return PwmDuty(hardware)
    return _firmware_duty(hardware)
