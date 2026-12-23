"""Ambient light shifts change HSV saturation even for the same printed ink."""
from copy import deepcopy
import unittest

import cv2
import numpy as np

from agv.linecam import DEFAULT_CONFIG, PatchTracker, analyze


def print_frame(hue, lift, sat=100, dark=True, rival=False, shift=0):
    # Camera floor, measured ink and black tape. A common BGR lift leaves
    # channel differences invariant, but takes the ink below S=90.
    hsv = np.full((120, 160, 3), (0, 0, 158), np.uint8)
    hsv[:, 16+shift:136+shift] = (hue, sat, 112)
    if dark:
        hsv[:, 64+shift:89+shift] = (0, 0, 53)
    if rival:
        hsv[:, -22:] = (23, 110, 112)
    return cv2.add(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR), (lift, lift, lift, 0))


class PatchBrightness(unittest.TestCase):
    def test_almost_equal_background_and_ink_cannot_supply_a_shadow_reference(self):
        hsv = np.full((120, 160, 3), (0, 0, 110), np.uint8)
        hsv[:, 16:136] = (66, 65, 112)
        obs = analyze(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR), DEFAULT_CONFIG)
        t = PatchTracker(DEFAULT_CONFIG)
        for _ in range(4):
            self.assertIsNone(t.update(obs, ('visit', 'green')))

    def test_moving_print_survives_ambient_lift_without_relabeling_pixels(self):
        cfg = deepcopy(DEFAULT_CONFIG)
        cfg['patch']['colors'] = {'a': [[58, 74]], 'b': [[112, 146]],
                                  'c': [[172, 179], [0, 6]]}
        for hue, name in [(66, 'a'), (137, 'b'), (178, 'c')]:
            with self.subTest(name=name):
                tracker = PatchTracker(cfg)
                events = []
                for i, lift in enumerate((16, 20, 18, 0, 18)):
                    a = analyze(print_frame(hue, lift, shift=i), cfg)
                    if lift:
                        self.assertLess(a.patch_fracs[name], cfg['patch']['off_frac'])
                    events.append(tracker.update(a, ('edge', name)))
                self.assertEqual(events, [None, None, name, None, None])
                self.assertTrue(tracker.supports_active(a))

    def test_faint_interval_does_not_split_one_visit(self):
        tracker = PatchTracker(DEFAULT_CONFIG)
        events = []
        for sat in [118]*3 + [58]*7 + [118]*3:
            a = analyze(print_frame(66, 20, sat=sat), DEFAULT_CONFIG)
            events.append(tracker.update(a, ('edge', 'green')))
        self.assertEqual(list(filter(None, events)), ['green'])

    def test_illumination_correction_needs_route_and_independent_reference(self):
        for expected, kw in [(None, {}), ('purple', {}), ('green', {'dark': False}),
                             ('green', {'rival': True}), ('green', {'sat': 68})]:
            with self.subTest(expected=expected, kw=kw):
                tracker = PatchTracker(DEFAULT_CONFIG)
                key = ('edge', expected) if expected else None
                for lift in (16, 20, 18, 16):
                    a = analyze(print_frame(66, lift, **kw), DEFAULT_CONFIG)
                    self.assertIsNone(tracker.update(a, key))
                self.assertIsNone(tracker.active)
