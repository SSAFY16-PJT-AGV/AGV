"""Regression fixtures for a glossy dark stripe and a hue gap on a printed patch."""
import unittest

import cv2
import numpy as np

from agv.linecam import DEFAULT_CONFIG, analyze, merge_config, PatchTracker


def sample(offset=0, mirror=False):
    # The stronger chroma is on one side of the gap. A muted edge alone can
    # exceed the entry area on the opposite side, even before a turn.
    frame = np.empty((240, 320, 3), dtype=np.uint8)
    frame[:, :46] = (100 + offset, 170, 155)
    frame[:, 46:226] = (101 + offset, 155, 185)
    frame[:, 226:] = (104 + offset, 113, 170)
    frame[:, 114:161] = (5, 46, 121)
    frame[72:125, 114:161, 2] = 81
    if mirror:
        frame = frame[:, ::-1]
    return cv2.cvtColor(frame, cv2.COLOR_HSV2BGR)


class PatchContrast(unittest.TestCase):
    def config(self, off=0):
        cfg = merge_config(DEFAULT_CONFIG, {})
        cfg['patch']['colors'] = {'a': [[91+off, 100+off]], 'b': [[104+off, 124+off]]}
        return cfg

    def test_muted_tail_cannot_win_a_boundary_patch(self):
        for off in (0, -50):
            cfg = self.config(off)
            tracker = PatchTracker(cfg)
            events = [tracker.update(analyze(sample(off), cfg)) for _ in range(3)]
            self.assertEqual(events, [None, None, 'a'])

    def test_no_assignment_from_gap_alone(self):
        hsv = np.full((240, 320, 3), [102, 153, 175], dtype=np.uint8)
        a = analyze(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR), self.config())
        self.assertFalse(any(a.patch_fracs.values()))

    def test_small_saturated_edge_does_not_overrule_clear_area_support(self):
        # In a previous capture most chromatic pixels were in calibrated
        # bands. The strong half alone preferred the wrong neighbour.
        f = np.empty((240, 320, 3), np.uint8)
        f[:, :28] = (100, 210, 80)
        f[:, 28:178] = (102, 185, 76)
        f[:, 178:] = (107, 132, 70)
        a = analyze(cv2.cvtColor(f, cv2.COLOR_HSV2BGR), self.config())
        self.assertGreater(a.patch_fracs['b'], .4)
        self.assertLess(a.patch_fracs['a'], .2)

    def test_local_stripe_has_two_coloured_shoulders_and_continues(self):
        for flip, x in ((False,137), (True,182)):
            a = analyze(sample(mirror=flip), self.config())
            self.assertEqual(len(a.rows[a.ctrl_idx][1]), 1)
            self.assertAlmostEqual(a.rows[a.ctrl_idx][1][0], x, delta=2)

    def test_bright_or_isolated_desaturated_holes_are_not_lines(self):
        f = sample()
        f[:, 114:161] = 202
        a = analyze(f, self.config())
        self.assertFalse(a.rows[a.ctrl_idx][1])
        y = a.rows[a.ctrl_idx][0]
        f[y-2:y+3, 114:161] = 121
        a = analyze(f, self.config())
        self.assertFalse(a.rows[a.ctrl_idx][1])

    def test_bright_blank_and_neutral_shadow(self):
        f = np.full((240,320,3), 180, np.uint8)
        f[:, 60:104] = 121
        a = analyze(f, self.config())
        self.assertFalse(a.rows[a.ctrl_idx][1])
        self.assertFalse(any(a.patch_fracs.values()))
