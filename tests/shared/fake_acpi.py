"""A stand-in for the kernel's ACPI debugger and the firmware behind it.

The product opens a terminal in raw mode instead of /sys/kernel/debug/acpi/acpidbg;
both answer each command and end with the prompt.
"""

import ctypes
import os
import select
import threading
import tty

from tests.shared.fake_laptop import FAN_OVERRIDE

READ_METHOD = b"\x14\x3cST83\x09\xa0\x33ECAV[#MU4T\xff\xffp\x0a\xffCMD_p\x0a\x83EDA1phEDA2ECACpEDA1`['MU4T\xa4`"
WRITE_METHOD = b"\x14\x3cST84\x0a\xa0\x33ECAV[#MU4T\xff\xffp\x0a\xffCMD_p\x0a\x84EDA1phEDA2piEDA3ECAC['MU4T\xa4\x00"
DSDT = b"DSDT\x00\x01" + READ_METHOD + b"\xa4\xff" + WRITE_METHOD
CONTROLLER = r"\_SB.PC00.LPCB.EC0"
IN_OPEN = 0x20
PROMPT = b"\n- "


class FakeFirmware:
    """The fan duty of one laptop, reached only through debugger commands."""

    def __init__(self, test_case, laptop):
        self.duty = 0
        self.commands = []
        self._laptop = laptop
        self.fault = ""  # "silent", or "deaf" to ignore writes
        self._master, slave = os.openpty()
        tty.setraw(slave)
        name = os.ttyname(slave)
        self._others = (self._watch(name), slave)
        self._describe(laptop, name)
        self._worker = (threading.Event(), threading.Thread(target=self._serve, daemon=True))
        self._worker[1].start()
        test_case.addCleanup(self.close)

    @staticmethod
    def _watch(path):
        # A terminal does not tell its other side about each opening; inotify does.
        libc = ctypes.CDLL(None, use_errno=True)
        descriptor = libc.inotify_init1(os.O_NONBLOCK)
        if descriptor < 0 or libc.inotify_add_watch(descriptor, path.encode(), IN_OPEN) < 0:
            raise OSError(ctypes.get_errno(), "inotify")
        return descriptor

    @staticmethod
    def _describe(laptop, terminal):
        laptop.write("bus/acpi/devices/PNP0C09:00/path", r"\_SB_.PC00.LPCB.H_EC")
        laptop.write("bus/acpi/devices/PNP0C09:01/path", r"\_SB_.PC00.LPCB.EC0_")
        table = laptop.sysfs / "firmware/acpi/tables/DSDT"
        table.parent.mkdir(parents=True)
        table.write_bytes(DSDT)
        debugger = laptop.sysfs / "kernel/debug/acpi/acpidbg"
        debugger.parent.mkdir(parents=True)
        debugger.symlink_to(terminal)

    def calls(self, method):
        """Arguments of every call of one method."""
        return [words[2:] for words in self.commands if words[1] == f"{CONTROLLER}.{method}"]

    def step(self):
        """What the firmware does once a second: 100% at full speed, else its own plan of 0."""
        self.duty = 0 if self._laptop.number(FAN_OVERRIDE) else 255
        return self.duty

    def close(self):
        """Hang up."""
        if self._worker[0].is_set():
            return
        self._worker[0].set()
        self._worker[1].join(5)
        for descriptor in (self._master, *self._others):
            os.close(descriptor)

    def _serve(self):
        while not self._worker[0].is_set():
            ready = select.select([self._others[0], self._master], [], [], 0.02)[0]
            if self._others[0] in ready:
                os.read(self._others[0], 4096)
                self._say(b"\n")
            if self._master in ready:
                for line in os.read(self._master, 4096).decode().splitlines():
                    self._say(self._answer(line.split()))

    def _say(self, text):
        if self.fault != "silent":
            os.write(self._master, text + PROMPT)

    def _answer(self, words):
        self.commands.append(words)
        _evaluate, method, _fan, *value = words
        if method == f"{CONTROLLER}.ST84":
            if self.fault != "deaf":
                self.duty = int(value[0])
            return self._integer(0)
        if method == f"{CONTROLLER}.ST83":
            return self._integer(self.duty)
        return b"Evaluation failed with status AE_NOT_FOUND\n"

    @staticmethod
    def _integer(value):
        return f"Evaluation returned object 0, external buffer length 18\n [Integer] = {value:016X}\n\n".encode()
