"""Stepped fan curve: validation and level decisions."""

import importlib
import sys
import unittest
from pathlib import Path

_BIN_DIR = Path(__file__).resolve().parents[3] / "bin"
if str(_BIN_DIR) not in sys.path:
    sys.path.insert(0, str(_BIN_DIR))

curves = importlib.import_module("asus_fan_curve")


class TestCurveValidation(unittest.TestCase):
    """Only curves the controller can follow safely are accepted."""

    def test_levels_are_ordered_and_the_lowest_starts_at_zero(self):
        """Order and first start are normalized."""
        curve = curves.validate_curve({"full": 85, "quiet": 44, "balanced": 60})
        self.assertEqual(list(curve.items()), [("quiet", 0), ("balanced", 60), ("full", 85)])
        self.assertEqual(curves.validate_curve({"balanced": 0, "full": 70}), {"balanced": 0, "full": 70})

    def test_unsafe_curves_are_refused(self):
        """Each rule has its own refusal."""
        for raw in (
            {},
            {"quiet": 0},
            {"quiet": 0, "turbo": 70},
            {"quiet": 0, "full": 70.5},
            {"quiet": 0, "full": True},
            {"quiet": 0, "full": 39},
            {"quiet": 0, "full": 96},
            {"quiet": 0, "balanced": 60, "full": 64},
            {"quiet": 0, "balanced": 80, "full": 60},
        ):
            with self.subTest(raw=raw), self.assertRaises(curves.CurveError):
                curves.validate_curve(raw)


class TestCurveController(unittest.TestCase):
    """Level decisions for a sequence of temperature samples."""

    def setUp(self):
        """Follow the default curve: balanced from 60, full from 85."""
        self.controller = curves.CurveController(curves.DEFAULT_CURVE)

    def _run(self, samples, start=0.0):
        return [self.controller.decide(value, start + 2 * index) for index, value in enumerate(samples)]

    def test_first_sample_decides_at_once(self):
        """There is nothing to wait for at start."""
        self.assertEqual(self._run([87]), ["full"])

    def test_one_spike_is_ignored_and_a_lasting_rise_is_not(self):
        """Stepping up needs two samples in a row."""
        self.assertEqual(self._run([50, 88, 50]), ["quiet"] * 3)
        self.assertEqual(self._run([88, 88], start=10), ["quiet", "full"])

    def test_critical_temperature_never_waits(self):
        """95 °C means full speed immediately, even without that level."""
        controller = curves.CurveController({"quiet": 0, "balanced": 60})
        self.assertEqual(controller.decide(50, 0), "quiet")
        self.assertEqual(controller.decide(95, 2), "full")

    def test_step_down_waits_for_distance_and_time(self):
        """Close to the step nothing changes; well below it the hold applies."""
        self.controller.decide(65, 0)
        self.assertEqual(self._run([57] * 10, start=2), ["balanced"] * 10)
        self.assertEqual(self._run([55] * 6, start=30), ["balanced"] * 5 + ["quiet"])

    def test_warm_sample_restarts_the_hold(self):
        """A brief return above the step starts the wait again."""
        self.controller.decide(65, 0)
        self.assertEqual(self._run([55, 55, 58, 55, 55, 55, 55], start=2), ["balanced"] * 7)

    def test_reset_forgets_level_and_samples(self):
        """After a sensor failure the next sample counts as the first."""
        self._run([50])
        self.controller.reset()
        self.assertIsNone(self.controller.level)
        self.assertEqual(self._run([87], start=9), ["full"])
