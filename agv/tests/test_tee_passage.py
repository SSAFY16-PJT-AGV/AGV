"""Map-confirmed branch passage, no camera or motors."""
import unittest

import cv2

from agv.linecam import analyze, merge_config, DEFAULT_CONFIG
from agv.tests import test_tee_contrast as contrast
from agv.tests.test_tee_surface import view


def sample(shift, side="left", hue=60, defect=None, scale=1):
    hsv = view(shift=shift, hue=hue, defect=defect).hsv.copy()
    # A pale shoulder at the upper main stripe defeats the single-row
    # colour test. The branch crosses the steering row between exposures.
    hsv[84:128, 211:246] = (hue, 74, 151)
    if defect in ("adjacent", "different", "both"):
        lo = DEFAULT_CONFIG["patch"]["colors"]["green"][0][0]
        hsv[84:128, 211:275] = ((lo-1 if defect != "different" else lo-6), 155, 145)
        if defect == "both":
            hsv[84:128, 100:167] = (lo-1, 155, 145)
    if defect == "mixed":
        hsv[:, :91] = (113, 180, 151)
    if side == "right":
        hsv = hsv[:, ::-1]
    return cv2.cvtColor(hsv.repeat(scale, 0).repeat(scale, 1), cv2.COLOR_HSV2BGR)


def runner():
    c = contrast.PatchTeeRouteTests.approach()
    c.cfg = merge_config(c.cfg, {"geom": {"tee_patch_length_mm": 160.}})
    c.junc.lw = 29.
    c.odo = 450.
    return c


class MappedPassageTests(unittest.TestCase):
    def test_registered_colour_and_moving_arm_locate_the_axle(self):
        c = runner()
        for i in (0, 6, 12, 18):
            before = c.odo
            cmd = c.step(sample(i), .05)
            if c.v_plan:
                break
            previous = before
        self.assertIsNotNone(c.v_plan)
        self.assertEqual(c.v_plan["kind"], "spur_in")
        self.assertEqual(c.v_plan["side"], "left")
        self.assertGreater(min(cmd), 0.)
        self.assertEqual(c.state, "follow")
        self.assertTrue(c.tee.last["mapped"])
        self.assertLessEqual(previous, c.v_plan["axle"].origin)
        self.assertLessEqual(c.v_plan["axle"].origin, before)
        self.assertEqual(c.ex.spur["state"], "entering")
        self.assertIsNone(c.v_plan["axle"].stop)

    def test_opposed_branches_cannot_commit_even_with_a_legacy_hit(self):
        c = runner()
        hsv = view().hsv.copy()
        hsv[162:214, :] = (0, 9, 31)
        hsv[162:214, 176:208] = (0, 35, 110)
        image = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
        # A fragmented cross may give the ordinary single-side detector
        # enough support, while dark tape reaches both image edges.
        c.tee.update = lambda *args: {"type": "tee", "side": "left"}
        cmd = c.step(image, .05)
        self.assertNotEqual(c.ex.spur["state"], "entering")
        self.assertEqual((cmd, c.state), ((0., 0.), "hold"))

    def test_transit_and_wrong_occurrence_do_not_authorize_a_turn(self):
        for case in ("transit", "occurrence", "heading", "uncalibrated"):
            c = runner()
            if case == "occurrence":
                c.ex._route_pos = 0
            elif case == "heading":
                c.ex.spur["dir"] = "r" if c.ex.spur["dir"] == "f" else "f"
            elif case == "transit":
                c.ex.spur = None
                c._stop_req = None
            else:
                c.cfg = DEFAULT_CONFIG
            for i in (0, 6, 12, 18):
                c.step(sample(i), .05)
            self.assertIsNone(c.v_plan, case)

    def test_no_activation_on_ambiguous_pixels_or_reverse_motion(self):
        for case in ("mixed", "opposite", "reverse", "frozen", "late", "straight"):
            c = runner()
            if case == "late":
                c.odo = c._stop_req["pos"]
            seq = {"reverse": (21, 16, 10, 4), "frozen": (13,)*4}.get(case, (0, 6, 12, 18))
            for i in seq:
                im = sample(i, "right" if case == "opposite" else "left", defect=case)
                if case == "straight":
                    im = contrast.PatchTeeRouteTests.image("straight", 0)
                c.step(im, .05)
                self.assertIsNone(c.v_plan, case)
                self.assertNotEqual(c.state, "pivot", case)

class CrossingTimeTests(unittest.TestCase):
    def observe(self, seq, side="left", hue=60, colour="green", scale=1, defect=None,
                start=0., gap=.05, dx=5., visit_changed=False):
        from agv.tee_passage import observe
        visit = {"side": side}
        prior = None
        hits = []
        for j, shift in enumerate(seq):
            image = sample(shift, side=side, hue=hue, defect=defect, scale=scale)
            an = analyze(image, DEFAULT_CONFIG)
            prior, event = observe(an, DEFAULT_CONFIG, dict(visit) if visit_changed else visit,
                                   colour, (180 if side == "left" else 139)*scale,
                                   start+gap*j, dx*j, prior)
            if event:
                hits.append(event)
        return hits

    def test_mirrored_across_colours_and_resolutions(self):
        for side in ("left", "right"):
            for hue, colour in ((60, "green"), (115, "blue")):
                for scale in (1, 2):
                    with self.subTest(side=side, colour=colour, scale=scale):
                        hits = self.observe([0, 6, 10, 18, 22], side, hue, colour, scale)
                        self.assertEqual(len(hits), 1)
                        (t, pos), measured = hits[0]
                        self.assertTrue(.10 < t < .15)
                        self.assertTrue(10 < pos < 15)
                        self.assertAlmostEqual(measured["stem_x"]/scale,
                                               192 if side == "left" else 127, delta=4)

    def test_no_trigger_for_colour_alone_or_invalid_geometry(self):
        for bad in ("break", "stem", "cross", "dark_cross", "edge", "duplicate",
                    "thin", "no_tip", "missing_bottom"):
            with self.subTest(defect=bad):
                self.assertFalse(self.observe([0, 6, 10, 18, 22], defect=bad))

    def test_adjacent_hue_is_local_to_one_shoulder_of_a_known_patch(self):
        for defect, accepted in (("adjacent", True), ("different", False), ("both", False)):
            hits = self.observe((0, 6, 10, 18), defect=defect)
            self.assertEqual(bool(hits), accepted, defect)

    def test_arm_covers_bottom_row_only_towards_branch(self):
        from agv.tee_passage import observe
        for side in ("left", "right"):
            for damage in ("branch", "opposite", "missing"):
                prior = None
                visit = {"side": side}
                for j, shift in enumerate((0, 6, 10, 21)):
                    im = sample(shift)
                    if j == 3:
                        if damage == "branch":
                            im[228:, 150:180] = im[230, 190]
                        elif damage == "opposite":
                            im[228:, 190:245] = im[230, 190]
                        else:
                            im[228:] = im[230, 270]
                    an = analyze(im if side == "left" else im[:, ::-1].copy(), DEFAULT_CONFIG)
                    prior, hit = observe(an, DEFAULT_CONFIG, visit, "green",
                                         180 if side == "left" else 139, .05*j, 5.*j, prior)
                self.assertEqual(bool(hit), damage == "branch", (side, damage))

    def test_stale_reverse_or_wrong_visit_does_not_bridge_frames(self):
        for options in (dict(dx=0), dict(dx=-2), dict(gap=.21), dict(visit_changed=True)):
            self.assertFalse(self.observe([0, 6, 10, 18, 22], **options))
        for offsets in ((18, 10, 6), (0, 0, 0), (18, 22), (-13, 18)):
            self.assertFalse(self.observe(offsets))
