"""Synthetic shelf approaches. No camera, peer, or motor is opened."""
import unittest

import cv2
import numpy as np

from agv.linecam import DEFAULT_CONFIG, TeeTracker, analyze, merge_config
from agv.tests import test_tee_contrast as contrast


def oblique(defect=None, side="right", scale=1):
    floor, stem, arm = (60, 120, 120), (170, 22, 84), (165, 22, 48)
    hsv = np.empty((240, 320, 3), np.uint8)
    hsv[:] = floor
    cv2.fillConvexPoly(hsv, np.int32([[29,65], [58,65], [140,239], [82,239]]), stem)
    if defect != "straight":
        cv2.fillConvexPoly(hsv, np.int32([[98,158], [204,90], [250,90], [108,217], [84,195]]), arm)
    if defect == "gap":
        hsv[174:179, 103:190] = floor
    if defect in ("cross", "saturated"):
        cv2.line(hsv, (92,192), (5,239), arm if defect == "cross" else (115,100,31), 42)
    if defect == "lower":
        hsv[209:] = floor
    if defect == "wrong":
        hsv[220:, 100:] = (15, 120, 120)
    if defect == "break":
        hsv[169:172] = floor
    if defect == "no_tip":
        hsv[130:150, 103:200] = (166, 22, 105)
    if defect == "early":
        hsv = np.roll(hsv, -24, axis=0)
    if side == "left":
        hsv = hsv[:, ::-1]
    return cv2.cvtColor(hsv.repeat(scale, 0).repeat(scale, 1), cv2.COLOR_HSV2BGR)


def approaching_bar(right=False):
    # Full width one scan ahead, but only the near edge of the bar has
    # reached the control row. The latter is just below the width cutoff.
    hsv = cv2.cvtColor(contrast.muted_frame(), cv2.COLOR_BGR2HSV)
    hsv[160:166, :180] = (5, 33, 108)
    hsv[160:166, :52] = (5, 30, 54)
    hsv[192:211, :64] = (60, 72, 135)
    hsv[198:211, :140] = (60, 72, 135)
    if right:
        hsv = hsv[:, ::-1]
    return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)


class ApproachTests(unittest.TestCase):
    def test_patch_glare_changes_saturation_without_erasing_colour(self):
        # A bright patch shoulder loses saturation. A darker section of
        # the same arm gains saturation even with unchanged channel spread.
        for defect in (None, "no_hue", "gap", "opposite"):
            hsv = cv2.cvtColor(contrast.muted_frame(), cv2.COLOR_BGR2HSV)
            hsv[225:, 113:140] = (60, 50, 165) if defect != "no_hue" else (5, 50, 165)
            hsv[166:211, 60:85] = (5, 57, 99)
            if defect == "gap":
                hsv[166:211, 68:80] = (60, 110, 135)
            if defect == "opposite":
                hsv[173:195, 180:] = (5, 57, 99)
            frame = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
            for offset in (-6, 0, 6):
                with self.subTest(defect=defect, offset=offset):
                    tr = TeeTracker(DEFAULT_CONFIG)
                    image = np.clip(frame.astype(np.int16)+offset, 0, 255).astype(np.uint8)
                    an = analyze(image, DEFAULT_CONFIG)
                    # A marginal shoulder alone must not advance the
                    # normal detector, even across repeated frames.
                    self.assertIsNone(tr.update(an, 159.5, 40., "left", "green"))
                    self.assertIsNone(tr.update(an, 159.5, 40., "left", "green"))
                    tr = TeeTracker(DEFAULT_CONFIG)
                    fore = analyze(approaching_bar(), DEFAULT_CONFIG)
                    self.assertIsNone(tr.update(fore, 159.5, 40., "left", "green"))
                    hit = tr.update(an, 159.5, 40., "left", "green")
                    self.assertEqual(hit is not None, defect is None)

    def test_oblique_fit_needs_both_stripes_and_a_single_expected_arm(self):
        for scale in (1, 2):
            for side in ("left", "right"):
                for defect in (None, "straight", "cross", "gap", "lower", "wrong",
                               "break", "no_tip", "saturated", "early"):
                    with self.subTest(scale=scale, side=side, defect=defect):
                        tracker = TeeTracker(DEFAULT_CONFIG)
                        a = analyze(oblique(defect, side, scale), DEFAULT_CONFIG)
                        x = 90*scale if side == "right" else 230*scale-1
                        self.assertIsNone(tracker.update(a, x, 27*scale, side, "green"))
                        hit = tracker.update(a, x, 27*scale, side, "green")
                        if defect is None:
                            self.assertEqual(hit, {"type": "tee", "side": side})
                            self.assertTrue(tracker.last["oblique"])
                            self.assertIsNone(tracker.update(a, x, 27*scale, side, "green"))
                        else:
                            self.assertIsNone(hit)

    def test_no_oblique_turn_on_wrong_context_or_stale_tracking(self):
        a = analyze(oblique(), DEFAULT_CONFIG)
        for args in ((90., None, None), (90., "right", None), (90., "left", "green"),
                     (90., "right", "red"), (155., "right", "green"), (None, "right", "green")):
            tracker = TeeTracker(DEFAULT_CONFIG)
            for _ in range(3):
                self.assertIsNone(tracker.update(a, args[0], 27., args[1], args[2]))

    def test_preview_needs_control_row_and_respects_confirmation_count(self):
        for side in ("left", "right"):
            right = side == "right"
            fore = analyze(approaching_bar(right), DEFAULT_CONFIG)
            bar = analyze(contrast.muted_frame(right=right), DEFAULT_CONFIG)
            config = merge_config(DEFAULT_CONFIG, {"tee": {"confirm_frames": 3}})
            tr = TeeTracker(config)
            for a in (fore, fore, fore, bar):
                self.assertIsNone(tr.update(a, 159.5, 40., side, "green"))
            self.assertEqual(tr.update(bar, 159.5, 40., side, "green"), {"type": "tee", "side": side})
            self.assertTrue(tr.last["preview"])
            for bad in (None, "wrong", "missing"):
                tr = TeeTracker(DEFAULT_CONFIG)
                self.assertIsNone(tr.update(fore, 159.5, 40., side, "green"))
                if bad is not None:
                    col = "blue" if bad == "wrong" else None
                    self.assertIsNone(tr.update(fore, 159.5, 40., side, col))
                self.assertEqual(bool(tr.update(bar, 159.5, 40., side, "green")), bad is None)

    def test_preview_projects_from_the_first_control_row_sighting(self):
        runner = contrast.PatchTeeRouteTests.approach()
        runner.odo = 450.
        runner.patch.update(analyze(contrast.PatchTeeRouteTests.image("straight", 0), DEFAULT_CONFIG))
        runner.step(approaching_bar(), .06)
        self.assertIsNone(runner.v_plan)
        expected = runner.odo + runner.ctrl_ahead
        runner.step(contrast.muted_frame(), .12)
        self.assertIsNotNone(runner.v_plan)
        self.assertAlmostEqual(runner.v_plan["stop"], expected)

    def test_oblique_approach_stays_on_stem_or_stops(self):
        runner = contrast.PatchTeeRouteTests.approach()
        runner.odo = 450.
        runner.follow.last_x = 229.
        runner.junc.lw = 27.
        for _ in range(2):
            runner.step(oblique(side="left"), .05)
        self.assertIsNotNone(runner.v_plan)
        self.assertEqual(runner.v_plan["side"], "left")
        self.assertAlmostEqual(runner.follow.last_x, 229., delta=10)
        # A detached arm cannot become the approach line while waiting
        # for the drive axle to reach the intersection.
        arm_only = np.full((240,320,3), 160, np.uint8)
        cv2.line(arm_only, (150,120), (165,239), (25,25,25), 35)
        self.assertEqual(runner.step(arm_only, .06), (0., 0.))
        self.assertEqual(runner.state, "follow")
        self.assertAlmostEqual(runner.follow.last_x, 229., delta=10)
