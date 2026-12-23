"""Automatic tape brightness at the low-contrast boundary."""
import unittest

import numpy as np

from agv.linecam import DEFAULT_CONFIG, Follower, analyze, line_thresholds


def stripe(floor, tape, center=160):
    frame = np.full((240, 320, 3), floor, np.uint8)
    frame[:, center-20:center+20] = tape
    return frame


class LineBrightness(unittest.TestCase):
    def test_one_level_does_not_erase_a_tracked_line(self):
        # Measured floor / tape percentiles around the three recorded losses.
        for floor, tape in ((138, 82), (131, 78), (133, 79)):
            for center in (110, 160, 210):
                follower = Follower(DEFAULT_CONFIG)
                for change in (0, 1, 3, 2, 1, 0):
                    a = analyze(stripe(floor, tape + change, center), DEFAULT_CONFIG)
                    self.assertEqual(len(a.rows[a.ctrl_idx][1]), 1)
                    x = follower.target(a, lw=40.)
                    self.assertAlmostEqual(x, center - .5, delta=1.)

    def test_auto_cutoff_is_continuous_across_the_old_boundary(self):
        for floor in (90, 131, 138, 160, 200):
            values = [line_thresholds(stripe(floor, tape)[:, :, 0], DEFAULT_CONFIG['line'])[0]
                      for tape in range(int(floor * .58), int(floor * .63) + 1)]
            self.assertLess(max(abs(b-a) for a, b in zip(values, values[1:])), 2.)

    def test_weak_estimate_does_not_expand_colour_or_infer_forks(self):
        a = analyze(stripe(138, (0, 0, 83)), DEFAULT_CONFIG)
        self.assertIsNone(a.line_v)
        self.assertAlmostEqual(a.v_dark, .2 * 138)
        self.assertFalse(a.rows[a.ctrl_idx][1])
        self.assertIsNone(Follower(DEFAULT_CONFIG).target(a))

    def test_plain_floor_blackout_and_soft_shadows_do_not_steer(self):
        for floor, shade in ((138, 138), (0, 0), (138, 105), (180, 121), (190, 126)):
            a = analyze(stripe(floor, shade), DEFAULT_CONFIG)
            self.assertIsNone(Follower(DEFAULT_CONFIG).target(a))

    def test_weak_cutoff_requires_one_interior_longitudinal_stripe(self):
        for boxes in (((0, 240, 85, 235),), ((185, 207, 80, 230),),
                      ((0, 240, 0, 49),), ((0, 240, 80, 120), (0, 240, 180, 220))):
            frame = np.full((240, 320, 3), 138, np.uint8)
            for top, bottom, left, right in boxes:
                frame[top:bottom, left:right] = 83
            a = analyze(frame, DEFAULT_CONFIG)
            self.assertFalse(a.rows[a.ctrl_idx][1])
            self.assertIsNone(Follower(DEFAULT_CONFIG).target(a))

    def test_dark_control_stripe_keeps_priority_over_a_pale_candidate(self):
        frame = stripe(138, 83, 210)
        frame[160:225, 120:140] = 22
        a = analyze(frame, DEFAULT_CONFIG)
        self.assertIsNone(a.line_v)
        self.assertEqual(a.rows[a.ctrl_idx][1], [129.5])

    def test_strong_contrast_custom_split_and_manual_settings(self):
        auto = dict(DEFAULT_CONFIG['line'], v_split=.2, v_dark_split=.1)
        v = stripe(150, 60)[:, :, 0]
        self.assertEqual(line_thresholds(v, auto), (78., 69., 150., 60.))
        manual = dict(auto, v_auto=False, v_max=86, v_dark=53)
        self.assertEqual(line_thresholds(v, manual), (86, 53, None, None))
