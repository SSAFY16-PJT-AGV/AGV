"""Shelf pivot distance calibration, no motor or camera access."""
import unittest

from agv.linecam import DEFAULT_CONFIG, analyze, merge_config
from agv.tee_approach import AxleApproach
from agv.tests.test_tee_axle import stripe


def plan(advance=None, timed=True):
    geom = {"tee_patch_length_mm": 160.}
    if advance is not None:
        geom["dock_turn_advance_mm"] = advance
    cfg = merge_config(DEFAULT_CONFIG, {"geom": geom})
    return AxleApproach(cfg, "green", 450., 116., 46., pivot_in_place=timed)


class ShelfTurnAdvanceTests(unittest.TestCase):
    def test_advance_uses_measured_distance_only_for_timed_shelf_turns(self):
        for step in (1.8, 3.5, 5.):
            original, earlier, untimed, legacy = plan(), plan(10.), plan(10., False), plan(None, False)
            for i in range(48):
                frame = analyze(stripe(18 + 4*i), DEFAULT_CONFIG)
                for p in (original, earlier, untimed, legacy):
                    self.assertIsNone(p.update(frame, 450. + step*i, .05, 192.))
                if earlier.stop is not None:
                    break
            self.assertIsNotNone(earlier.stop)
            self.assertEqual(earlier.ratio, original.ratio)
            self.assertAlmostEqual((original.stop - earlier.stop)*earlier.ratio, 10.)
            self.assertEqual(earlier.arc, 0.)
            self.assertEqual((untimed.stop, untimed.arc), (legacy.stop, legacy.arc))

    def test_advance_cannot_skip_patch_measurement(self):
        for value in (-1, 36., 50., True, "10", float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                plan(value)
