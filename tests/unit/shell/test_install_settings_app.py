"""Installing, refreshing and removing ZenBook Settings in a staged root."""

from __future__ import annotations

import ast
import re
import shlex
import subprocess
import sys
import unittest
from pathlib import Path

from tests.unit.shell.shell_install_test_base import InstallTestBase
from tests.unit.shell.shell_test_utils import PROJECT_ROOT, run_bash_c, run_shell_script

UNIT = "asus-settings.service"
STATIC_FILES = (
    "etc/dbus-1/system.d/org.github.ventura8.AsusZenBook.conf",
    "usr/share/dbus-1/system-services/org.github.ventura8.AsusZenBook.service",
    "usr/share/polkit-1/actions/org.github.ventura8.AsusZenBook.policy",
    "usr/local/share/applications/org.github.ventura8.AsusZenBookSettings.desktop",
    "usr/local/share/icons/hicolor/scalable/apps/asus-zenbook-linux-tools.svg",
)
STATE = "var/lib/asus-zenbook-linux-tools/1000"


class SettingsInstallTestCase(InstallTestBase):
    """Run the real installer scripts with a recording systemctl."""

    def setUp(self):
        """Record every systemctl call instead of touching the computer."""
        super().setUp()
        self.calls = Path(self.tmp_dir) / "systemctl.log"
        self.environment = self._build_install_env("WMI")
        self._systemctl(f'echo "$*" >> {shlex.quote(str(self.calls))}\n[ "$1" = is-system-running ] && echo running')

    def _systemctl(self, body):
        self._write_stubs({"systemctl": f"#!/bin/sh\n{body}\nexit 0\n"})
        self.environment["SYSTEMCTL_CMD"] = str(Path(self.tmp_dir) / "mock-bin" / "systemctl")

    def _install(self):
        result = run_shell_script(self.script_path, env=self.environment, timeout=25)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.calls.unlink(missing_ok=True)

    def _refresh(self):
        return run_shell_script(self.script_path, env=self.environment, timeout=25, args=["--refresh"])

    def _systemctl_calls(self):
        return self.calls.read_text(encoding="utf-8").splitlines() if self.calls.exists() else []

    def _settings_modules(self):
        return sorted(path.name for path in (PROJECT_ROOT / "bin").glob("asus_settings_*.py"))


class TestSettingsInstall(SettingsInstallTestCase):
    """The app comes and goes with the WMI component."""

    def test_everything_needed_is_installed(self):
        """Every module, the bus and polkit policies, the launcher and the icon."""
        self._install()
        for name in [*self._settings_modules(), "asus_fan_curve.py", "asus_fan_duty.py"]:
            self.assertTrue((self.bin_dir / name).is_file(), name)
        for name in STATIC_FILES:
            self.assertTrue((self.dest_dir / name).is_file(), name)
        self.assertTrue((self.sys_dir / UNIT).is_file())
        for name in ("asus_settings_app.py", "asus_settings_service.py"):
            self.assertTrue((self.bin_dir / name).stat().st_mode & 0o111, name)

    def test_smoke_check_knows_the_window_modules(self):
        """Images without GTK skip exactly the modules that import it."""
        smoke = (PROJECT_ROOT / "scripts/run_distro_install_smoke.sh").read_text(encoding="utf-8")
        listed = ast.literal_eval(re.search(r"for part in (\(.*?\))", smoke)[1])
        importing = [
            path.stem.removeprefix("asus_settings_")
            for path in (PROJECT_ROOT / "bin").glob("asus_settings_*.py")
            if "from asus_settings_gtk import" in path.read_text(encoding="utf-8")
        ]
        self.assertEqual(sorted(listed), sorted([*importing, "gtk"]))

    def test_installed_modules_load_without_the_checkout(self):
        """No module of the service or the curve is missing from the list."""
        self._install()
        script = "import asus_settings_core, asus_settings_idle, asus_settings_curve_model, asus_telemetry_identity"
        result = subprocess.run(
            [sys.executable, "-B", "-c", script], cwd=self.bin_dir, capture_output=True, text=True, check=False, timeout=15
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def _installed_settings_files(self):
        paths = [self.bin_dir / name for name in self._settings_modules()]
        paths += [self.dest_dir / name for name in STATIC_FILES]
        return [str(path) for path in paths if path.exists()]

    def test_uninstall_leaves_nothing(self):
        """Removal covers the same lists as installation."""
        self._install()
        state = self.dest_dir / "var/lib/asus-zenbook-linux-tools"
        state.mkdir(parents=True, exist_ok=True)
        for name in ("settings.json", "installation-id"):
            (state / name).write_text("{}", encoding="utf-8")
        self.environment.update(SKIP_PKG_REMOVE="1")
        self._systemctl('case "$1" in is-active) echo inactive; exit 3 ;; esac')
        result = run_shell_script(PROJECT_ROOT / "uninstall.sh", env=self.environment, timeout=25)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(self._installed_settings_files(), [])
        self.assertFalse(state.exists())
        self.assertFalse((self.sys_dir / UNIT).exists())

    def test_touchpad_alone_has_no_settings_app(self):
        """Without the hotkey component there is nothing to open the app."""
        self.environment["NONINTERACTIVE_CHOICE"] = "TOUCHPAD"
        self._install()
        self.assertFalse((self.sys_dir / UNIT).exists())
        self.assertFalse((self.bin_dir / "asus_settings_app.py").exists())


class TestRefresh(SettingsInstallTestCase):
    """Package upgrades update what is installed and nothing else."""

    def test_nothing_installed_is_left_alone(self):
        """An unconfigured package stays unconfigured after an upgrade."""
        result = self._refresh()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.bin_dir.exists())
        self.assertEqual(self._systemctl_calls(), [])

    def test_upgrade_from_a_version_without_the_app(self):
        """Old daemon files are replaced; the new service is enabled and started once."""
        self._install()
        (self.sys_dir / UNIT).unlink()
        (self.bin_dir / "asus_settings_app.py").unlink()
        stale = self.bin_dir / "asus_hotkey_daemon_impl.py"
        stale.write_text("old\n", encoding="utf-8")
        result = self._refresh()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Installed components updated.", result.stdout)
        self.assertEqual(stale.read_bytes(), (PROJECT_ROOT / "bin" / stale.name).read_bytes())
        self.assertTrue((self.bin_dir / "asus_settings_app.py").is_file())
        calls = self._systemctl_calls()
        self.assertIn(f"enable {UNIT}", calls)
        self.assertIn(f"start {UNIT}", calls)
        self.assertIn("try-restart asus-hotkey-daemon.service", calls)
        self.assertFalse((self.sys_dir / "asus-touchpad-share.service").exists())

    def test_disabled_service_stays_disabled(self):
        """A second upgrade must not enable what the user switched off."""
        self._install()
        self.assertEqual(self._refresh().returncode, 0)
        changed = [call for call in self._systemctl_calls() if call.split()[0] in ("enable", "start")]
        self.assertEqual(changed, [])

    def _old_boot_link(self):
        """Enable the unit the way 1.1.0 did."""
        link = self.sys_dir / "multi-user.target.wants" / UNIT
        link.parent.mkdir(exist_ok=True)
        link.symlink_to(self.sys_dir / UNIT)
        return link

    def test_boot_target_of_an_enabled_service_is_corrected(self):
        """1.1.0 made an ordering cycle, so systemd could drop the service at boot."""
        self._install()
        link = self._old_boot_link()
        self.assertEqual(self._refresh().returncode, 0)
        self.assertFalse(link.is_symlink())
        calls = self._systemctl_calls()
        self.assertLess(calls.index(f"enable {UNIT}"), calls.index("daemon-reload"))
        self.assertIn(f"start {UNIT}", calls)

    def test_old_boot_link_is_kept_when_enabling_fails(self):
        """A failed upgrade must not leave the service disabled."""
        self._install()
        link = self._old_boot_link()
        self._systemctl('[ "$1" = enable ] && exit 1')
        self.assertNotEqual(self._refresh().returncode, 0)
        self.assertTrue(link.is_symlink())

    def test_installing_again_corrects_the_boot_target(self):
        """The installer itself repairs an existing setup too."""
        self._install()
        link = self._old_boot_link()
        self._install()
        self.assertFalse(link.is_symlink())

    def test_other_components_are_refreshed(self):
        """Touchpad and sound files are updated when installed."""
        self._setup_sound_install_stubs(self.environment)
        self.environment["NONINTERACTIVE_CHOICE"] = "TOUCHPAD SOUND"
        self._install()
        stale = [self.bin_dir / "asus_touchpad_share.py", self.bin_dir / "asus-sound-fix.sh"]
        for path in stale:
            path.write_text("old\n", encoding="utf-8")
        self.assertEqual(self._refresh().returncode, 0)
        for path in stale:
            self.assertEqual(path.read_bytes(), (PROJECT_ROOT / "bin" / path.name).read_bytes())
        self.assertFalse((self.sys_dir / "asus-hotkey-daemon.service").exists())

    def test_without_running_systemd_only_files_change(self):
        """Containers and image builds have no manager to restart anything."""
        self._install()
        self._systemctl(f'echo "$*" >> {shlex.quote(str(self.calls))}\n[ "$1" = is-system-running ] && echo offline')
        self.assertEqual(self._refresh().returncode, 0)
        self.assertEqual(self._systemctl_calls(), ["is-system-running"])

    def test_failures_are_reported(self):
        """A service that does not restart makes the refresh fail."""
        self._install()
        self._systemctl('case "$1" in is-system-running) echo running ;; try-restart) exit 1 ;; esac')
        self.assertNotEqual(self._refresh().returncode, 0)
        (self.bin_dir / "asus_hotkey_daemon_impl.py").unlink()
        (self.bin_dir / "asus_hotkey_daemon_impl.py").mkdir()
        (self.bin_dir / "asus_hotkey_daemon_impl.py" / "asus_hotkey_daemon_impl.py").mkdir()
        result = self._refresh()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Failed to refresh the wmi component", result.stderr)


class TestRefreshGnome(SettingsInstallTestCase):
    """The Shell extension and the MyASUS key of an existing GNOME setup."""

    def setUp(self):
        """Install, then describe a GNOME user configured by an older version."""
        super().setUp()
        self._install()
        self.home = Path(self.tmp_dir) / "home"
        self.home.mkdir()
        self.settings = Path(self.tmp_dir) / "gsettings.log"
        self.state = self.dest_dir / STATE
        self.state.mkdir(parents=True)
        for name, value in (("desktop_family", "gnome"), ("target_user", "testuser")):
            (self.state / name).write_text(f"{value}\n", encoding="utf-8")
        self._setup_gnome_install_stubs(self.environment)
        self._write_stubs({"getent": f'#!/bin/sh\necho "testuser:x:1000:1000:t:{self.home}:/bin/sh"\n'})

    def _bind_key(self, value):
        log = shlex.quote(str(self.settings))
        self._write_stubs(
            {
                "gsettings": f'#!/bin/sh\necho "$*" >> {log}\n[ "$1" = get ] && echo "{value}"\n'
                '[ "$1" = list-keys ] && printf "control-center\\ncontrol-center-static\\n"\nexit 0\n'
            }
        )

    def _settings_written(self):
        lines = self.settings.read_text(encoding="utf-8").splitlines()
        return [line for line in lines if line.startswith("set ")]

    def test_extension_is_updated_and_the_old_key_binding_released(self):
        """GNOME's own Settings must stop taking the MyASUS key."""
        self._bind_key("['XF86Launch1', '<Super>F12']")
        old = run_bash_c(
            f". {shlex.quote(str(PROJECT_ROOT / 'lib/install-gnome.sh'))}; printf %s \"$_ASUS_GNOME_OLD_SETTINGS_BINDING\"",
            timeout=10,
        ).stdout
        self._bind_key(old)
        result = self._refresh()
        self.assertEqual(result.returncode, 0, result.stderr)
        extension = self.home / ".local/share/gnome-shell/extensions/asus-window-swap@ventura8.github.com/extension.js"
        source = PROJECT_ROOT / "gnome/asus-window-swap@ventura8.github.com/extension.js"
        self.assertEqual(extension.read_bytes(), source.read_bytes())
        written = " ".join(self._settings_written())
        self.assertIn("control-center ['']", written)
        self.assertIn("control-center-static ['']", written)
        self.assertTrue((self.state / "orig_control_center_static").is_file())

    def test_key_changed_by_the_user_is_kept(self):
        """Only the binding an older install made is released."""
        self._bind_key("['<Super>i']")
        self.assertEqual(self._refresh().returncode, 0)
        self.assertEqual(self._settings_written(), [])

    def test_without_a_session_only_the_extension_changes(self):
        """An upgrade while logged out must not fail."""
        self._bind_key("[]")
        (Path(self.tmp_dir) / "dbus" / "1000" / "bus").unlink()
        self.assertEqual(self._refresh().returncode, 0)
        self.assertFalse(self.settings.exists())

    def test_other_desktops_are_left_alone(self):
        """KDE users have no GNOME extension to update."""
        self._bind_key("[]")
        (self.state / "desktop_family").write_text("kde\n", encoding="utf-8")
        self.assertEqual(self._refresh().returncode, 0)
        self.assertFalse((self.home / ".local").exists())


if __name__ == "__main__":
    unittest.main()
