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


def _osd_calls(manager, level):
    """Return the numeric arguments ShowOsd passed to a Shell indicator API."""
    source = _EXTENSION.read_text(encoding="utf-8")
    source = re.sub(r"^import (Meta|\* as Main|\{Extension\}) .*$", "", source, flags=re.MULTILINE)
    source = source.replace("export default class", "class")
    script = (
        f"{_SHELL_BOUNDARY}\n{source}\nconst Main = {{osdWindowManager: {manager}}};\n"
        f"new AsusWindowSwapExtension().ShowOsd('display-brightness-symbolic', {level});\n"
        "print(JSON.stringify(calls));\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "osd.js"
        path.write_text(script, encoding="utf-8")
        result = subprocess.run(
            [shutil.which("gjs") or "gjs", "-m", str(path)], capture_output=True, text=True, timeout=20, check=True
        )
    return json.loads(result.stdout)


class TestWindowSwapShowOsd(unittest.TestCase):
    """The ScreenPad brightness bar must be visible on every screen."""

    def test_current_shell_shows_every_screen(self):
        manager = "{showAll: record('showAll'), showOne: record('showOne'), show: record('show')}"
        self.assertEqual(_osd_calls(manager, 0.4), [["showAll", 0.4, 1]])

    def test_older_shell_shows_every_screen(self):
        self.assertEqual(_osd_calls("{show: record('show')}", 0.4), [["show", -1, 0.4, 1]])

    def test_level_is_clamped(self):
        self.assertEqual(_osd_calls("{showAll: record('showAll')}", 7), [["showAll", 1, 1]])


if __name__ == "__main__":
    unittest.main()
