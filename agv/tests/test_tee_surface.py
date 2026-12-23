"""Wide-angle shelf approaches. The upper stem is outside the patch ROI."""
import unittest

import cv2
import numpy as np

from agv.linecam import DEFAULT_CONFIG, TeeTracker, analyze, merge_config


def view(side="left", shift=0, gain=1., defect=None, scale=1, hue=60, offset=0):
    floor = (hue, 154, 144)
    tape = (155, 29, 89)
    hsv = np.empty((240, 320, 3), np.uint8)
    hsv[:] = floor
    stem = np.array([[174, 0], [201, 0], [218, 239], [166, 239]])
    cv2.fillConvexPoly(hsv, stem, tape)
    y = 149 + shift
    cv2.fillConvexPoly(hsv, np.array([[0, y-10], [181, y], [181, y+61], [0, y+44]]),
                       (5, 44, 56))
    # A real strip of tape, barely above the global brightness threshold.
    hsv[y+1:y+51, 105:151] = (5, 48, 82)
    hsv[y+10:y+49, 151:181] = (0, 35, 56)
    if defect == "break":
        hsv[:, 133:141] = floor
    elif defect == "stem":
        hsv[125:133, 150:230] = floor
    elif defect == "cross":
        hsv[159:181, 200:] = (120, 28, 91)
    elif defect == "dark_cross":
        hsv[162:181, 200:] = (120, 134, 35)
    elif defect == "edge":
        hsv[:, 216:] = (60, 5, 148)
    elif defect == "duplicate":
        hsv[:, 239:277] = tape
    elif defect == "thin":
        hsv[y-15:y+35, :166] = floor
    elif defect == "shadow":
        hsv[:, 34:164, 1] = 140
    elif defect == "no_tip":
        hsv[:, :166, 2] = 110
    elif defect == "missing_bottom":
        hsv[223:] = floor
    if offset:
        hsv = np.roll(hsv, offset, axis=1)
    if side == "right":
        hsv = hsv[:, ::-1]
    img = cv2.cvtColor(hsv.repeat(scale, 0).repeat(scale, 1), cv2.COLOR_HSV2BGR)
    return analyze(cv2.convertScaleAbs(img, alpha=gain), DEFAULT_CONFIG)


class SurfaceTeeTests(unittest.TestCase):
    def test_tracker_on_arm_needs_measured_contact_with_stem(self):
        # A moving highlight can bias steering towards the visible tip
        # while the upper and lower main stripe still agree on their axis.
        for dx, accepted in ((39, True), (68, False), (-39, False)):
            with self.subTest(dx=dx):
                tr = TeeTracker(DEFAULT_CONFIG)
                for dy in (0, 5):
                    hit = tr.update(view(shift=dy), 192.-dx, 29., "left", "green")
                self.assertEqual(bool(hit), accepted)

    def test_glint_inside_a_verified_t_is_not_a_gap_or_a_white_patch(self):
        for hsv, accepted in (((140, 12, 137), True), ((60, 154, 144), False),
                              ((90, 0, 205), False)):
            with self.subTest(hsv=hsv):
                tr = TeeTracker(DEFAULT_CONFIG)
                for dy in (0, 5):
                    a = view(shift=dy)
                    frame = a.hsv.copy()
                    frame[161:205, 184:201] = hsv
                    a = analyze(cv2.cvtColor(frame, cv2.COLOR_HSV2BGR), DEFAULT_CONFIG)
                    hit = tr.update(a, 165., 29., "left", "green")
                self.assertEqual(bool(hit), accepted)

    def test_disconnected_bar_cannot_become_the_requested_branch(self):
        # A strong-looking band to one side of a blank column does not
        # connect to the tracked main line, even when both probes see it.
        for side in ("left", "right"):
            tr = TeeTracker(DEFAULT_CONFIG)
            an = view(side=side, defect="break")
            x = 180 if side == "left" else 139
            an.raw[an.ctrl_idx] = [(0, 116)] if side == "left" else [(203, 319)]
            for row in (an.ctrl_idx-3, an.ctrl_idx+3):
                an.raw[row] = [(x-12, x+12)]
            for _ in range(3):
                self.assertIsNone(tr.update(an, x, 25., side, "green"))

    def test_displaced_tracker_and_split_arm_on_a_confirmed_patch(self):
        for side in ("left", "right"):
            for hue, color in ((60, "green"), (115, "blue")):
                for scale, gain in ((1, .8), (1, 1.12), (2, 1.)):
                    with self.subTest(side=side, color=color, scale=scale, gain=gain):
                        tr = TeeTracker(DEFAULT_CONFIG)
                        x = (165 if side == "left" else 154)*scale
                        for shift in (0, 6):
                            an = view(side, shift, gain, scale=scale, hue=hue)
                            old = list(an.raw[an.ctrl_idx])
                            hit = tr.update(an, x, 29*scale, side, color)
                            self.assertEqual(old, an.raw[an.ctrl_idx])
                            if not shift:
                                self.assertIsNone(hit)
                        self.assertEqual(hit, dict(type="tee", side=side))
                        self.assertTrue(tr.last["surface"])
                        self.assertAlmostEqual(tr.last["stem_x"]/scale,
                                               192 if side == "left" else 127, delta=4)

    def test_do_not_join_actual_gaps_or_turn_at_a_crossing(self):
        for defect in ("break", "stem", "cross", "dark_cross", "edge", "duplicate",
                       "thin", "shadow", "no_tip", "missing_bottom"):
            with self.subTest(defect=defect):
                tr = TeeTracker(DEFAULT_CONFIG)
                for shift in (0, 5, 9):
                    self.assertIsNone(tr.update(view(shift=shift, defect=defect),
                                                165., 29., "left", "green"))

    def test_require_consistent_geometry_patch_and_route(self):
        normal = view()
        for args in ((normal, 165., None, None), (normal, 165., "left", "blue"),
                     (normal, 165., "left", None), (normal, 165., "right", "green"),
                     (normal, 75., "left", "green"), (normal, None, "left", "green"),
                     (view(offset=-28), 140., "left", "green"),
                     (view(shift=-35), 165., "left", "green")):
            tr = TeeTracker(DEFAULT_CONFIG)
            self.assertIsNone(tr.update(normal, 165., 29., "left", "green"))
            self.assertIsNone(tr.update(args[0], args[1], 29., args[2], args[3]))
            self.assertIsNone(tr.update(normal, 165., 29., "left", "green"))
        tr = TeeTracker(merge_config(DEFAULT_CONFIG, {"tee": {"confirm_frames": 3}}))
        for i in range(4):
            hit = tr.update(view(shift=2*i), 165., 29., "left", "green")
            self.assertEqual(bool(hit), i == 2)
