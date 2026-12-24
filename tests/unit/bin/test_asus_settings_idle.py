"""Keyboard discovery and event watching on named pipes."""

import importlib
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_BIN_DIR = Path(__file__).resolve().parents[3] / "bin"
if str(_BIN_DIR) not in sys.path:
    sys.path.insert(0, str(_BIN_DIR))

idle = importlib.import_module("asus_settings_idle")


class TestKeyboardDiscovery(unittest.TestCase):
    """Only devices with letter keys count."""

    def test_letter_keys_tell_keyboards_from_buttons(self):
        """A power button and a device without key data are skipped."""
        with tempfile.TemporaryDirectory() as directory:
            for name, keys in (("event0", "10000000000000 0"), ("event3", "3802078f850d001 fffffffffffffffe")):
                path = Path(directory) / "input" / name / "device" / "capabilities"
                path.mkdir(parents=True)
                (path / "key").write_text(keys + "\n", encoding="utf-8")
            (Path(directory) / "input" / "event9").mkdir()
            found = idle.keyboard_nodes(Path(directory), Path("/dev/input"))
        self.assertEqual(found, {Path("/dev/input/event3")})


class TestKeyWatcher(unittest.TestCase):
    """Keyboards are opened, followed and closed."""

    def setUp(self):
        """Use a pipe as the keyboard and record the event loop's part."""
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        self.node = Path(directory) / "event3"
        os.mkfifo(self.node)
        self.nodes = {self.node}
        self.watched = {}
        self.removed = []
        self.keys = []
        self.watcher = idle.KeyWatcher(lambda: set(self.nodes), self._watch, self.removed.append, lambda: self.keys.append(1))
        self.addCleanup(self.watcher.close)

    def _watch(self, descriptor, ready):
        self.watched[descriptor] = ready
        return 100 + descriptor

    def test_keys_are_reported_without_their_content(self):
        """Pending data is drained and reported once; the watch stays."""
        self.watcher.refresh(True)
        self.watcher.refresh(True)
        descriptor, ready = self.watched.popitem()
        with open(self.node, "wb", buffering=0) as keyboard:
            keyboard.write(b"x" * 5000)
            self.assertTrue(ready(descriptor))
        self.assertEqual(self.keys, [1])

    def test_unplugged_keyboard_is_closed_and_reopened(self):
        """End of file ends the watch; the next refresh starts a new one."""
        self.watcher.refresh(True)
        descriptor, ready = self.watched.popitem()
        self.assertFalse(ready(descriptor))
        with self.assertRaises(OSError):
            os.fstat(descriptor)
        self.watcher.refresh(True)
        self.assertEqual(self.keys, [])
        self.assertTrue(os.fstat(max(self.watched)))

    def test_unwanted_and_unreadable_keyboards(self):
        """Closing removes the loop source; a vanished node is skipped."""
        self.watcher.refresh(True)
        descriptor = max(self.watched)
        self.watcher.refresh(False)
        self.assertEqual(self.removed, [100 + descriptor])
        self.nodes = {self.node.with_name("gone")}
        self.watcher.refresh(True)
        self.assertEqual(len(self.watched), 1)
