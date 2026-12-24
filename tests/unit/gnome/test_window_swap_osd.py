"""Run the extension's ShowOsd in GJS against each Shell indicator API."""

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

_EXTENSION = Path(__file__).resolve().parents[3] / "gnome/asus-window-swap@ventura8.github.com/extension.js"

# GNOME Shell and Mutter modules exist only inside a running Shell.
_SHELL_BOUNDARY = """
const Meta = {DisplayDirection: {}, WindowType: {}};
class Extension {}
const calls = [];
const record = name => (...args) => calls.push([name, ...args.filter(a => typeof a === 'number')]);
"""


def _show_osd(manager, level, monitors):
    """Run ShowOsd against a stand-in Shell; return its numeric calls and exit status."""
    source = _EXTENSION.read_text(encoding="utf-8")
    source = re.sub(r"^import (Meta|\* as Main|\{Extension\}) .*$", "", source, flags=re.MULTILINE)
    source = source.replace("export default class", "class")
    shell = {"primaryIndex": 0, "monitors": [{"width": w, "height": h} for w, h in monitors]}
    script = (
        f"{_SHELL_BOUNDARY}\n{source}\n"
        f"const Main = {{layoutManager: {json.dumps(shell)}, osdWindowManager: {manager}}};\n"
        f"new AsusWindowSwapExtension().ShowOsd('display-brightness-symbolic', {level});\n"
        "print(JSON.stringify(calls));\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "osd.js"
        path.write_text(script, encoding="utf-8")
        return subprocess.run(["gjs", "-m", str(path)], capture_output=True, text=True, timeout=20, check=False)


@unittest.skipIf(shutil.which("gjs") is None, "gjs is not installed")
class TestWindowSwapShowOsd(unittest.TestCase):
    """The ScreenPad brightness bar appears on the ScreenPad and nowhere else."""

    BOTH = ((1920, 1080), (1920, 550))
    CURRENT = "{showAll: record('showAll'), showOne: record('showOne'), show: record('show')}"

    def _calls(self, manager, level):
        result = _show_osd(manager, level, self.BOTH)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_current_shell_uses_the_screenpad(self):
        """GNOME 49 and later draw one bar on the chosen monitor."""
        self.assertEqual(self._calls(self.CURRENT, 0.4), [["showOne", 1, 0.4, 1]])

    def test_older_shell_uses_the_screenpad(self):
        """Earlier versions take the monitor index too."""
        self.assertEqual(self._calls("{show: record('show')}", 0.4), [["show", 1, 0.4, 1]])

    def test_level_is_clamped(self):
        """A level above the maximum shows a full bar."""
        self.assertEqual(self._calls(self.CURRENT, 7), [["showOne", 1, 1, 1]])

    def test_never_falls_back_to_the_main_screen(self):
        """Without a ScreenPad the call fails instead of using the main display."""
        result = _show_osd(self.CURRENT, 0.4, self.BOTH[:1])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ScreenPad is not in the layout", result.stderr)


if __name__ == "__main__":
    unittest.main()
