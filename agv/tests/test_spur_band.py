"""Departure tracker invariants. No motors, broker or camera."""
import os
import unittest
from types import SimpleNamespace

from agv.nav import NavMap
from agv.spur_start import Inward


class BandContinuityTests(unittest.TestCase):
    def setUp(self):
        path = os.path.join(os.path.dirname(__file__), '..', '..', 'maps', 'mat_ssafy_v3.json')
        self.navmap = NavMap.load(path)
        self.bar = Inward(self.navmap, 'D07')
        self.bar.phase = 'approach'
        self.bar.width = 43.
        self.bar._track((7, 9), .05, 1.)

    def test_gap_keeps_last_observation_but_breaks_crossing_streak(self):
        b = self.bar
        b._track((9, 11), .05, 1.)
        b.crossed, b.pivot_at = 2, 270.
        self.assertIsNone(b._track(None, .05, 1.))
        self.assertEqual((b.previous, b.closest, b.furthest_top), ((9, 11), 20, 9))
        self.assertEqual(b.crossed, 0)
        self.assertIsNone(b.pivot_at)
        self.assertIsNone(b._track((10, 12), .05, 1.))
        self.assertEqual(b.misses, 0)

    def test_gaps_or_flicker_cannot_prolong_a_stationary_track(self):
        b = self.bar
        for observed in (None, (7, 9), None):
            self.assertIsNone(b._track(observed, .125, .5))
        self.assertEqual(b._track(None, .125, .5), 'band')

    def test_reversal_and_jump_after_miss_remain_invalid(self):
        b = self.bar
        self.assertIsNone(b._track(None, .05, 1.))
        self.assertEqual(b._track((11, 13), .05, 1.), 'discontinuous')
        self.assertEqual(b._track((3, 5), .05, 1.), 'reversal')

    def test_missing_start_reference_is_not_motion_authority(self):
        self.assertEqual(Inward(self.navmap, 'D08')._track(None, .05, 1.), 'band')

    def test_coasting_without_a_current_stem_is_not_allowed(self):
        b = self.bar
        an = SimpleNamespace(ctrl_idx=10, raw=[[] for _ in range(10)] + [[(119, 160)], [(119, 161)]])
        b._track(None, .05, 1.)
        self.assertTrue(b._can_follow_stem(an, 139., 3))
        an.raw[10] = [(0, 99), (247, 319)]
        self.assertFalse(b._can_follow_stem(an, 139., 3))
        an.raw[10] = []
        self.assertFalse(b._can_follow_stem(an, 139., 3))
        an.raw[10] = [(119, 160)]
        b._track(None, .05, 1.)
        b._track(None, .05, 1.)
        self.assertFalse(b._can_follow_stem(an, 139., 3))
