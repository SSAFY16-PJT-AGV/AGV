"""Tee approach and pivot on a synthetic printed mat. No hardware."""
import unittest

import cv2
import numpy as np

from agv.linecam import merge_config
from agv.tests import test_tee_contrast as contrast
from agv.tests.test_tee_surface import view


def approaching():
    r = contrast.PatchTeeRouteTests.approach()
    r.odo = 450.
    r.cfg = merge_config(r.cfg, {"geom": {"tee_patch_length_mm": 160.}})
    r.junc.lw = 29.
    for shift in (0, 6):
        a = view(shift=shift)
        r.step(cv2.cvtColor(a.hsv, cv2.COLOR_HSV2BGR), .05)
    assert r.v_plan and r.v_plan["kind"] == "spur_in"
    return r


def stripe(edge, x=192, hue=60, arm=False):
    hsv = np.empty((240, 320, 3), np.uint8)
    hsv[:] = (15, 15, 184)
    hsv[max(0, int(edge)):] = (hue, 154, 144)
    hsv[:, x-23:x+24] = (155, 29, 62)
    if arm:
        hsv[177:215, :x+24] = (5, 25, 96)
        hsv[177:215, :x-53] = (5, 25, 38)
    return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)


class TeeAxleTests(unittest.TestCase):
    def test_one_clean_scan_row_cannot_switch_tracking_boundaries(self):
        from types import SimpleNamespace
        from agv.tee_approach import AxleApproach
        cfg = dict(patch=dict(colors=dict(mark=[[50, 89]])), geom=dict(tee_patch_length_mm=160))
        an = SimpleNamespace(raw=[[(75, 124)]], ctrl_idx=0)
        for side in ('left', 'right'):
            axle = AxleApproach(cfg, 'mark', 0., 116., 50.)
            tracker = SimpleNamespace(approach_x=lambda a, x, edge, width, clear=False:
                                      inside if edge == side else outside)
            for inside, outside, want in ((100, None, 100), (100, None, 100), (100, 101, 100),
                                          (100, 115, 100), (100, 101, 100), (None, 101, None),
                                          (100, 101, 100), (100, 101, 101), (None, 102, 102),
                                          (100, None, None)):
                self.assertEqual(axle.track(tracker, an, 100, side), want)

    def test_wide_tee_never_pulls_steering_onto_the_arm(self):
        r = approaching()
        for _ in range(4):
            left, right = r.step(stripe(4, arm=True), .05)
            self.assertGreater(min(left, right), 0.)
            self.assertAlmostEqual(r.follow.last_x, 192., delta=4)
            self.assertGreater(left, right)

    def test_slow_progress_requires_second_landmark_before_turn(self):
        r = approaching()
        start = r.odo
        for i in range(38):
            r.step(stripe(18+4*i), .05)
            self.assertEqual(r.state, 'follow')
        self.assertGreater(r.odo-start, 150.)
        for i in range(38, 80):
            l, h = r.step(stripe(18+4*i), .05)
            if r.state == "pivot":
                break
        self.assertEqual(r.state, 'pivot')
        self.assertEqual((l,h), (0.,0.))
        self.assertTrue(53 < i < 70, i)
        l,h = r.step(stripe(240), .05)
        self.assertLess(l, 0.)
        self.assertGreater(h, 0.)
        self.assertGreater(l+h, 0.)
        self.assertLessEqual(h, r.rc['pivot_speed'])
        self.assertAlmostEqual(r.speed_mm_s, 150.)

    def test_frozen_patch_cannot_authorize_an_extended_blind_drive(self):
        r = approaching()
        for _ in range(50):
            cmd = r.step(stripe(50), .05)
        self.assertEqual(cmd, (0.,0.))
        self.assertEqual(r.state, 'hold')
        self.assertEqual(r.hold_reason, 'line_lost')

    def test_camera_timeout_during_approach_requires_a_stop(self):
        r = approaching()
        self.assertEqual(r.step(stripe(40), .2), (0.,0.))
        self.assertEqual(r.state, 'hold')

    def test_dark_region_away_from_the_tracked_stem_is_not_the_stem(self):
        r = approaching()
        image = stripe(50)
        image[160:176, 246:290] = 30
        self.assertGreater(min(r.step(image, .05)), 0.)
        self.assertAlmostEqual(r.follow.last_x, 192., delta=3)

    def test_reflection_needs_a_full_row_and_three_consistent_edges(self):
        for remaining, ok in ((2, True), (0, False)):
            r = approaching()
            image = stripe(30)
            image[161:200-remaining*9, 168:198] = (160, 158, 161)
            cmd = r.step(image, .05)
            self.assertEqual(min(cmd) > 0., ok)
            if ok:
                self.assertAlmostEqual(r.follow.last_x, 192., delta=3)

    def test_no_entry_on_single_sided_patch_loss(self):
        r = approaching()
        for i in range(44):
            frame = stripe(18+4*i)
            frame[:, 220:] = (184, 184, 184)
            cmd = r.step(frame, .05)
        self.assertEqual((r.state, cmd), ('hold', (0.,0.)))
        self.assertFalse(r.resume())

    def test_lost_mainline_on_the_pivot_frame_latches_stop(self):
        r = approaching()
        for i in range(80):
            r.step(stripe(18+4*i), .05)
            if r.v_plan and r.odo >= r.v_plan["stop"] and i>45:
                break
        self.assertEqual(r.state, "follow")
        self.assertEqual(r.step(np.full((240,320,3), 170, np.uint8), .05), (0.,0.))
        self.assertEqual(r.state, 'hold')

    def test_an_opposite_fork_beyond_the_tee_is_not_a_new_steering_target(self):
        r = approaching()
        for i in range(8):
            r.step(stripe(15+4*i), .05)
        for extra in (12, 21, 32, 42):
            image = stripe(55)
            image[160:216, 209:215+extra] = (48, 48, 48)
            cmd = r.step(image, .05)
            self.assertGreater(min(cmd), 0.)
            self.assertAlmostEqual(r.follow.last_x, 192., delta=5.)

    def test_implausible_patch_jump_is_rejected(self):
        r = approaching()
        for edge in (30, 40, 50, 60, 70, 80, 90, 198):
            cmd = r.step(stripe(edge), .05)
        self.assertEqual((r.state,cmd), ('hold',(0.,0.)))

    def test_invalid_mat_geometry_stops_before_the_turn(self):
        r = contrast.PatchTeeRouteTests.approach()
        r.odo = 450.
        r.cfg = merge_config(r.cfg, {"geom": {"tee_patch_length_mm": 500.}})
        r.junc.lw = 29.
        for shift in (0, 6):
            cmd = r.step(cv2.cvtColor(view(shift=shift).hsv, cv2.COLOR_HSV2BGR), .05)
        self.assertEqual((r.state,cmd), ('hold',(0.,0.)))

    def test_clear_stem_still_visible_in_raw_scan_under_a_shadow(self):
        r = approaching()
        for i in range(7):
            r.step(stripe(20+4*i), .05)
        image = stripe(50)
        image[163:176, :168] = (109, 110, 114)
        image[163:176, 215:255] = (109, 110, 114)
        self.assertGreater(min(r.step(image, .05)), 0.)
        self.assertAlmostEqual(r.follow.last_x, 192., delta=4.)

    def test_stationary_edge_with_one_pixel_jitter_does_not_buy_travel(self):
        r = approaching()
        for i in range(48):
            edge = 20+i*4 if i < 10 else 60+i%2
            cmd = r.step(stripe(edge), .05)
        self.assertEqual((r.state,cmd), ("hold",(0.,0.)))

    def test_the_edge_cannot_freeze_after_crossing_the_control_row(self):
        r = approaching()
        for i in range(50):
            cmd = r.step(stripe(50+3*i), .05)
        self.assertEqual(r.state, "follow")
        for _ in range(10):
            cmd = r.step(stripe(197), .05)
        self.assertEqual((r.state,cmd), ("hold",(0.,0.)))

    def test_one_visible_frozen_shoulder_is_not_a_cleared_patch(self):
        r = approaching()
        for i in range(51):
            r.step(stripe(18+4*i), .05)
        self.assertEqual(r.state, "follow")
        frame = stripe(218)
        frame[:, 220:] = (184, 184, 184)
        for _ in range(10):
            cmd = r.step(frame, .05)
        self.assertEqual((r.state,cmd), ("hold",(0.,0.)))
