"""Curve edits stay valid whatever the user does."""

import importlib
import itertools
import sys
import unittest
from pathlib import Path

_BIN_DIR = Path(__file__).resolve().parents[3] / "bin"
if str(_BIN_DIR) not in sys.path:
    sys.path.insert(0, str(_BIN_DIR))

curves = importlib.import_module("asus_fan_curve")
model_module = importlib.import_module("asus_settings_curve_model")


class TestCurveModel(unittest.TestCase):
    """Moving, enabling and disabling steps."""

    def setUp(self):
        """Edit the default curve."""
        self.model = model_module.CurveModel()

    def test_steps_stop_at_their_neighbours(self):
        """A step can never pass the next one or the allowed range."""
        self.model.move("balanced", 99)
        self.assertEqual(self.model.start("balanced"), 80)
        self.model.move("balanced", 1)
        self.assertEqual(self.model.start("balanced"), 40)
        self.model.move("full", 99.6)
        self.assertEqual(self.model.start("full"), 95)
        self.assertEqual(self.model.limits("quiet"), (40, 35))

    def test_two_levels_always_remain(self):
        """The last two switches cannot be turned off."""
        self.model.set_enabled("balanced", False)
        self.assertEqual(self.model.curve(), {"quiet": 0, "full": 85})
        self.model.set_enabled("full", False)
        self.assertEqual(self.model.enabled, ["quiet", "full"])
        self.assertFalse(self.model.can_disable("performance"))

    def test_disabling_the_lowest_promotes_the_next(self):
        """The new lowest level applies from the bottom."""
        self.model.set_enabled("quiet", False)
        self.assertEqual(self.model.curve(), {"balanced": 0, "full": 85})

    def test_every_combination_of_edits_is_accepted_by_the_service(self):
        """Room is made when steps are squeezed at either end."""
        for low, high in itertools.product((40, 60, 90), (45, 85, 95)):
            for level in curves.LEVELS:
                model = model_module.CurveModel()
                model.move("full", high)
                model.move("balanced", low)
                model.set_enabled("performance", True)
                model.set_enabled(level, False)
                with self.subTest(low=low, high=high, level=level):
                    self.assertEqual(curves.validate_curve(model.curve()), model.curve())

    def test_unavailable_levels_are_dropped(self):
        """A saved step this laptop lacks is not offered."""
        model = model_module.CurveModel({"quiet": 0, "balanced": 60, "full": 85}, ("quiet", "balanced", "performance"))
        self.assertEqual(model.curve(), {"quiet": 0, "balanced": 60})
