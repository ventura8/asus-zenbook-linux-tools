"""Installed telemetry payloads must work for either hardware component alone."""

import os
import subprocess
import sys

from tests.unit.bin.attr_helpers import call_attr
from tests.unit.shell.shell_install_test_base import InstallTestBase
from tests.unit.shell.shell_test_utils import run_shell_script


def assert_component_payload(test, component):
    """Exercise the real staged installer, then import only its deployed files."""
    environment = call_attr(test, "_build_install_env", component)
    result = run_shell_script(test.script_path, env=environment, timeout=20)
    test.assertEqual(result.returncode, 0, result.stderr + result.stdout)
    for suffix in ("", "_config", "_errors", "_transport"):
        test.assertTrue((test.bin_dir / f"asus_telemetry{suffix}.py").is_file())
    version = (test.repo_root / "VERSION").read_text(encoding="utf-8").strip()
    test.assertEqual((test.bin_dir / "asus-zenbook-version").read_text(encoding="utf-8").strip(), version)
    imported = subprocess.run(
        [sys.executable, "-c", "import asus_telemetry; from asus_telemetry_config import release_version; print(release_version())"],
        cwd=test.bin_dir, env={**os.environ, "PYTHONPATH": str(test.bin_dir), "ASUS_TELEMETRY_ENABLED": "0"},
        capture_output=True, text=True, check=False, timeout=10,
    )
    test.assertEqual(imported.returncode, 0, imported.stderr)
    test.assertEqual(imported.stdout.strip(), version)


class TelemetryDeploymentTests(InstallTestBase):
    """No component may depend on the other component being selected."""

    def test_hotkey_only_payload(self):
        """WMI-only installation includes the complete telemetry dependency tree."""
        assert_component_payload(self, "WMI")

    def test_touchpad_only_payload(self):
        """Touchpad-only installation includes version and import-only modules."""
        assert_component_payload(self, "TOUCHPAD")
