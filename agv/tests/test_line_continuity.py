"""Steering observations independent of hue labels, route IDs and absolute exposure."""
import unittest
from types import SimpleNamespace

import cv2
import numpy as np

from agv.linecam import DEFAULT_CONFIG, Follower, analyze, merge_config
from agv.runner import ExploreRunner


def muted(v, hue, mirror=False, arm=False):
    # Low saturation foreground and shoulders. Brightness alone is ambiguous.
    hsv = np.full((240, 320, 3), (hue, 82, 132), np.uint8)
    hsv[:, 119:155] = (5, 30, v)
    if arm:
        hsv[132:, 119:155] = (5, 45, 154)  # glare under the crossing
        hsv[175:212, :88] = (0, 20, 64)
    bgr = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    return cv2.flip(bgr, 1) if mirror else bgr


def runner():
    cfg = merge_config(DEFAULT_CONFIG, {'stall': {'enabled': False}})
    log = SimpleNamespace(log=lambda *args, **kwargs: None)
    return ExploreRunner(cfg, log)


def blank():
    return np.full((240, 320, 3), 190, np.uint8)


class LineContinuity(unittest.TestCase):
    def test_relative_contrast_survives_global_threshold_change(self):
        for hue in (12, 65, 135):
            for mirror in (False, True):
                follower = Follower(DEFAULT_CONFIG)
                for v in (76, 83, 90, 83, 76):
                    a = analyze(muted(v, hue, mirror), DEFAULT_CONFIG)
                    self.assertFalse(any(a.patch_fracs.values()))
                    x = follower.target(a, lw=36)
                    self.assertIsNotNone(x)
                    self.assertAlmostEqual(x, 182.5 if mirror else 136.5, delta=2)

    def test_arm_is_not_a_corner_even_before_a_hold(self):
        for flip in (False, True):
            r = runner()
            for v in (76, 83, 90):
                r.step(muted(v, 40, flip, arm=True), .05)
                self.assertAlmostEqual(r.follow.last_x, 182.5 if flip else 136.5, delta=3)
            r.step(blank(), .05)
            self.assertIsNone(r.search_side)

    def test_resume_uses_new_support_and_clears_derivative_and_search(self):
        r = runner()
        r.follow.last_x, r.follow.prev_err = 16., -0.8
        r.follow.missed, r.search_side, r.lost_s = 0, 'left', .4
        r._do_stop(dict(hold=True, reason='goal'))
        self.assertTrue(r.resume())
        self.assertIsNone(r.follow.last_x)
        self.assertIsNone(r.follow.prev_err)
        self.assertIsNone(r.search_side)
        self.assertEqual(r.step(blank(), .05), (0., 0.))
        self.assertIsNone(r.search_side)
        for _ in range(3):
            out = r.step(muted(84, 120, arm=True), .05)
        self.assertTrue(min(out) > 0)
        self.assertAlmostEqual(r.follow.last_x, 136.5, delta=3)

    def test_no_turn_or_blind_restart_on_side_fragment_alone(self):
        for flip in (False, True):
            r = runner()
            r.follow.last_x = 245 if flip else 75
            r._do_stop(dict(hold=True, reason='goal'))
            r.resume()
            f = blank()
            f[183:206, :90] = 35
            for frame in [cv2.flip(f, 1) if flip else f] * 4 + [blank()] * 22:
                self.assertEqual(r.step(frame, .05), (0., 0.))
                self.assertIsNone(r.search_side)
            self.assertEqual(r.finish_reason, 'line_lost')

    def test_waiting_for_evidence_keeps_disconnect_fence(self):
        r = runner()
        r._do_stop(dict(hold=True, reason='goal'))
        r.resume()
        lost = [False]
        r.arm_unstarted_disconnect_guard(lambda: lost[0])
        self.assertEqual(r.step(blank(), .05), (0., 0.))
        lost[0] = True
        self.assertEqual(r.step(muted(70, 60), .05), (0., 0.))
        self.assertEqual(r.state, 'hold')
        self.assertEqual(r.hold_reason, 'link_lost')

    def test_one_edge_hit_does_not_authorize_a_pivot(self):
        r = runner()
        f = blank()
        f[186:202, 57:101] = 24
        r.step(f, .05)
        r.step(blank(), .05)
        self.assertIsNone(r.search_side)

    def test_restart_needs_a_longitudinal_run_even_after_blank_frames(self):
        for a, b, y0, y1 in ((100, 221, 165, 212), (25, 51, 0, 240)):
            r = runner()
            r._do_stop(dict(hold=True, reason='goal'))
            r.resume()
            f = blank()
            f[y0:y1, a:b] = 24
            for frame in (blank(), f, f, f):
                self.assertEqual(r.step(frame, .05), (0., 0.))

    def test_stable_edge_then_unrelated_fragment_is_not_an_exit(self):
        r = runner()
        for x in (162, 120, 80):
            f = blank()
            f[:, x-15:x+16] = 24
            r.step(f, .05)
        f = blank()
        f[186:203, 21:51] = 24
        r.step(f, .05)
        self.assertNotEqual(r.follow.last_x, 35.5)
        r.step(blank(), .05)
        self.assertIsNone(r.search_side)

    def test_wide_slanted_curve_keeps_both_boundaries_in_motion(self):
        for flip in (False, True):
            f = blank()
            cv2.fillPoly(f, [np.array([[0, 157], [130, 157], [190, 230], [107, 230]])], (24,)*3)
            a = analyze(cv2.flip(f, 1) if flip else f, DEFAULT_CONFIG)
            x = a.rows[a.ctrl_idx][1][0]
            self.assertTrue(Follower._supported(a, x))

    def test_merge_straddling_edge_is_trackable_but_cannot_start_a_pivot(self):
        f = blank()
        f[171:202, 18:126] = 24
        f[202:, 12:54] = 24
        f[202:, 78:135] = 24
        for flip in (False, True):
            t = Follower(DEFAULT_CONFIG)
            t.last_x, t.missed = (223. if flip else 96.), 0
            a = analyze(cv2.flip(f, 1) if flip else f, DEFAULT_CONFIG)
            self.assertIsNotNone(t.target(a, lw=54))
            self.assertIsNone(t.search_direction())

    def test_glare_crossing_one_row_preserves_two_sided_evidence(self):
        f = muted(85, 22, arm=True)
        f[91:103] = f[91:103, :1]
        a = analyze(f, DEFAULT_CONFIG)
        self.assertAlmostEqual(Follower(DEFAULT_CONFIG).target(a, lw=36), 136.5, delta=3)

    def test_no_neutral_shadow_or_one_shoulder_recovery(self):
        for f in (blank(), muted(90, 55)):
            if f[0, 0, 0] == 190:
                f[:, 110:144] = 126
            else:
                f[:, 155:] = f[:, 140:141]
            self.assertIsNone(Follower(DEFAULT_CONFIG).target(analyze(f, DEFAULT_CONFIG)))

    def test_explicit_fork_and_near_only_have_priority(self):
        a = analyze(muted(84, 120, arm=True), DEFAULT_CONFIG)
        a.rows[a.ctrl_idx] = (193, [102., 211.])
        a.widths[a.ctrl_idx] = [31., 31.]
        for side, expected in [('left', 102.), ('right', 211.)]:
            self.assertEqual(Follower(DEFAULT_CONFIG).target(a, choice=side), expected)
        f = muted(84, 120)
        f[140:] = 190
        self.assertIsNone(Follower(DEFAULT_CONFIG).target(analyze(f, DEFAULT_CONFIG), near_only=True))
