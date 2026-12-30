"""Saved settings survive damage and are replaced atomically."""

import importlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_BIN_DIR = Path(__file__).resolve().parents[3] / "bin"
if str(_BIN_DIR) not in sys.path:
    sys.path.insert(0, str(_BIN_DIR))

store_module = importlib.import_module("asus_settings_store")


class TestSettingsStore(unittest.TestCase):
    """Loading, validation and atomic saving."""

    def setUp(self):
        """Use a private state directory."""
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        self.root = Path(directory)
        self.store = store_module.SettingsStore(directory)

    def test_round_trip(self):
        """Every field comes back as saved."""
        curve = {"quiet": 0, "performance": 70}
        settings = store_module.SavedSettings(curve, True, 75, 123.5, 60, 45, True)
        self.store.save(settings)
        self.assertEqual(self.store.load(), settings)

    def test_missing_and_damaged_files_give_defaults(self):
        """No file is normal; damage is logged."""
        defaults = store_module.SavedSettings()
        self.assertEqual(self.store.load(), defaults)
        self.store.path.write_text("{", encoding="utf-8")
        with self.assertLogs("asus_settings_store", "WARNING"):
            self.assertEqual(self.store.load(), defaults)
        self.store.path.write_text("[]", encoding="utf-8")
        self.assertEqual(self.store.load(), defaults)

    def test_each_field_is_checked_on_its_own(self):
        """One bad value must not discard the good ones."""
        bad = {"curve": {"quiet": 0}, "curve_enabled": 1, "battery_limit": 5, "full_charge_until": True}
        self.store.path.write_text(json.dumps(bad | {"keyboard_timeout": 30}), encoding="utf-8")
        self.assertEqual(self.store.load(), store_module.SavedSettings(keyboard_timeout=30))
        bad = {"curve": 1, "battery_limit": True, "full_charge_until": "x", "keyboard_timeout": 7}
        self.store.path.write_text(json.dumps(bad), encoding="utf-8")
        self.assertEqual(self.store.load(), store_module.SavedSettings())
        for percent in (True, "50", 29, 101):
            self.store.path.write_text(json.dumps({"fan_percent": percent, "fan_percent_enabled": 1}), encoding="utf-8")
            self.assertEqual(self.store.load(), store_module.SavedSettings())

    def test_failed_save_keeps_the_old_file_and_leaves_no_litter(self):
        """A full disk must not damage what is already saved."""
        self.store.save(store_module.SavedSettings(battery_limit=60))
        changed = store_module.SavedSettings(battery_limit=80)
        with patch.object(os, "replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.store.save(changed)
        self.assertEqual(self.store.load().battery_limit, 60)
        self.assertEqual([path.name for path in self.root.iterdir()], ["settings.json"])
