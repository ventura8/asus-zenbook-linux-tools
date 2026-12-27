"""Booting with the settings service enabled, planned by the real systemd."""

import configparser
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.shared.private_bus import BUS_NAME, REPO_ROOT

UNIT = "asus-settings.service"
PROFILES = "power-profiles-daemon.service"
# The ordering of the real daemon, which starts after multi-user.target.
PROFILES_UNIT = """[Unit]
After=multi-user.target
[Service]
ExecStart=/bin/true
[Install]
WantedBy=graphical.target
"""
TARGETS = ("multi-user.target", "graphical.target")
OLD_INSTALL = "[Install]\nWantedBy=multi-user.target\n"


def read_ini(path):
    """A unit or bus service file; repeated keys keep the last value."""
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    parser.read(path, encoding="utf-8")
    return parser


class TestActivationFiles(unittest.TestCase):
    """The names that connect the bus with the unit."""

    def test_bus_starts_the_unit_through_its_alias(self):
        """A disabled unit has no alias, so the bus cannot start it."""
        activation = read_ini(REPO_ROOT / f"assets/dbus/{BUS_NAME}.service")["D-BUS Service"]
        unit = read_ini(REPO_ROOT / "systemd" / UNIT)
        self.assertEqual(activation["Name"], BUS_NAME)
        self.assertEqual(activation["User"], "root")
        self.assertEqual(activation["SystemdService"], unit["Install"]["Alias"])
        self.assertEqual(unit["Service"]["BusName"], BUS_NAME)

    def test_unit_does_not_wait_for_a_later_target(self):
        """Checked everywhere, also where systemd-analyze is missing."""
        unit = read_ini(REPO_ROOT / "systemd" / UNIT)
        self.assertIn(PROFILES, unit["Unit"]["After"])
        self.assertEqual(unit["Install"]["WantedBy"], "graphical.target")


@unittest.skipIf(shutil.which("systemd-analyze") is None, "not installed: systemd-analyze")
class TestBootOrder(unittest.TestCase):
    """Enable the units in a staged root and let systemd plan the boot."""

    def setUp(self):
        """Copy every unit of the project next to a power-profiles-daemon."""
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.units = self.root / "etc/systemd/system"
        self.units.mkdir(parents=True)
        for source in (REPO_ROOT / "systemd").glob("*.service"):
            self._copy_unit(source)
        (self.units / PROFILES).write_text(PROFILES_UNIT, encoding="utf-8")

    def _copy_unit(self, source):
        # The programs are not installed here; only the ordering matters.
        lines = source.read_text(encoding="utf-8").splitlines()
        kept = ["ExecStart=/bin/true" if line.startswith("ExecStart=") else line for line in lines if not line.startswith("ExecStop")]
        (self.units / source.name).write_text("\n".join(kept) + "\n", encoding="utf-8")

    def _enable_all(self):
        names = [path.name for path in self.units.glob("*.service")]
        command = ["systemctl", f"--root={self.root}", "enable", *names]
        result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)

    def _boot_problems(self, target):
        environment = {**os.environ, "SYSTEMD_UNIT_PATH": f"{self.units}:/usr/lib/systemd/system", "LC_ALL": "C"}
        command = ["systemd-analyze", "verify", "--man=no", target]
        result = subprocess.run(command, env=environment, capture_output=True, text=True, check=False, timeout=20)
        return [line for line in result.stderr.splitlines() if "cycle" in line]

    def test_nothing_is_dropped_at_boot(self):
        """Every enabled service keeps its place in both boot targets."""
        self._enable_all()
        self.assertTrue((self.units / "graphical.target.wants" / UNIT).is_symlink())
        for target in TARGETS:
            self.assertEqual(self._boot_problems(target), [], target)

    def test_enabling_creates_the_activation_name(self):
        """The bus finds the unit once it is enabled."""
        self._enable_all()
        self.assertEqual((self.units / f"dbus-{BUS_NAME}.service").resolve().name, UNIT)

    def test_the_check_notices_the_old_boot_target(self):
        """The unit of 1.1.0 was dropped at boot; this check must see that."""
        path = self.units / UNIT
        text = path.read_text(encoding="utf-8")
        path.write_text(text[: text.index("[Install]")] + OLD_INSTALL, encoding="utf-8")
        self._enable_all()
        self.assertIn(UNIT, " ".join(self._boot_problems("graphical.target")))


if __name__ == "__main__":
    unittest.main()
