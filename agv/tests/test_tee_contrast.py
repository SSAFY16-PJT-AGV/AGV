"""Synthetic patch observations only. The vertical tape is above the dark cutoff."""
import unittest

from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from agv.linecam import Analysis, DEFAULT_CONFIG, PatchTracker, TeeTracker, _runs, analyze
from agv.nav import NavMap, Navigator
from agv.runner import ExploreRunner


def observation(overlap="upper", side="left", scale=1, defect=None, shift=0):
    a = Analysis()
    a.h, a.w, a.ctrl_idx = 240*scale, 320*scale, 10
    a.mat_v, a.v_max = 128., 70.
    # 40 px wide neutral stem, coloured floor, darker horizontal tape.
    s = np.full((240, 320), 160, np.uint8)
    v = np.full_like(s, 128)
    s[:, 140:180], v[:, 140:180] = 20, 90
    top = (155 if overlap in ("upper", "both") else 168) + shift
    bottom = (221 if overlap in ("lower", "both") else 206) + shift
    s[top:bottom, :180], v[top:bottom, :180] = 20, 40
    if defect == "gap":
        s[162:165], v[162:165] = 160, 128
    if defect == "no_outer":
        s[142:149], v[142:149] = 160, 128
    if defect == "no_flank":
        s[140:154, 180:] = 20
    if defect == "opposite":
        s[155:161, :140], v[155:161, :140] = 160, 128
        s[155:161, 180:], v[155:161, 180:] = 20, 90
    if defect == "cross":
        # Only the intended side is black in the global mask.
        s[180:205, 180:], v[180:205, 180:] = 20, 90
    if defect == "skew_cross":
        # A reflective opposite arm entirely above the steering row.
        s[164:190, 180:], v[164:190, 180:] = 20, 90
    if defect == "detached":
        s[164:173, :140], v[164:173, :140] = 160, 128
    if defect == "straight":
        s[:, :140], v[:, :140] = 160, 128
    if defect == "unverified":
        s[top:bottom, :180], v[top:bottom, :180] = 20, 90
    if defect == "dark_tip":
        # Very dark tape can exceed the neutral saturation threshold and
        # still be present in the original line mask.
        s[top:bottom, :100], v[top:bottom, :100] = 125, 26
    if side == "right":
        s, v = s[:, ::-1], v[:, ::-1]
    s, v = (p.repeat(scale, 0).repeat(scale, 1) for p in (s, v))
    start = 132*scale
    a.patch_roi = np.zeros_like(s[start:]), s[start:], v[start:]
    a.patch_fracs = {"blue": .55}
    for y in np.linspace(.3*a.h, .96*a.h, 14).astype(int):
        runs = _runs(v[y] < a.v_max, 2)
        a.raw.append(runs)
        a.rows.append((int(y), [(l+r)/2. for l, r in runs]))
    a.raw_all = a.raw
    return a


def observe(tracker, a, side="left", color="blue"):
    return tracker.update(a, (a.w-1)/2., a.w/16., side, color)


def muted_frame(defect=None, right=False, scale=1):
    """Only the remote tip of the arm remains dark in the global mask."""
    hsv = np.empty((240, 320, 3), np.uint8)
    floor, tape = (60, 72, 135), (5, 33, 108)
    hsv[:] = floor
    hsv[:, 140:180] = tape
    hsv[166:211, :180] = tape
    hsv[166:211, :52] = (5, 30, 54)
    if defect == "break":
        hsv[166:211, 96:105] = floor
    if defect == "near_edge":
        # The lower edge bleeds into the relocated inner probe but there
        # are still two independent clear stem samples below it.
        hsv[211:225, :180] = tape
    if defect == "thin":
        hsv[166:189, :140] = hsv[197:211, :140] = floor
    if defect == "opposite":
        hsv[170:186, 180:] = tape
    if defect == "dark_cross":
        hsv[170:186, 180:] = (5, 60, 80)
    if defect == "black_cross":
        hsv[170:186, 180:] = (5, 110, 30)
    if defect in ("low_contrast", "no_background"):
        # Too little contrast for a global tape threshold. Only the far
        # end is significantly darker than the floor above and below it.
        hsv[166:211, :52] = (5, 30, 90)
        if defect == "no_background":
            hsv[212:, :65] = (5, 30, 90)
    if defect == "no_tip":
        hsv[166:211, :52] = tape
    if defect == "no_stem":
        hsv[218:, 140:180] = floor
    if defect == "wrong_flank":
        hsv[212:, 180:210] = (12, 72, 135)
    if defect == "mixed":
        hsv[:, 235:] = (12, 155, 135)
    if defect == "mixed_muted":
        hsv[:, 220:] = (12, 78, 135)
    if defect == "flat":
        hsv[:, 140:180, 2] = 131
    if right:
        hsv = hsv[:, ::-1]
    return cv2.cvtColor(hsv.repeat(scale, 0).repeat(scale, 1), cv2.COLOR_HSV2BGR)


class MutedPatchTests(unittest.TestCase):
    def test_fragment_requires_continuous_tape_and_coloured_shoulders(self):
        for side in ("left", "right"):
            for scale in (1, 2):
                for defect in (None, "low_contrast", "near_edge", "no_background", "break", "thin",
                               "opposite", "black_cross", "dark_cross", "no_tip",
                               "no_stem", "wrong_flank", "flat"):
                    with self.subTest(side=side, defect=defect, scale=scale):
                        a = analyze(muted_frame(defect, side == "right", scale), DEFAULT_CONFIG)
                        tr = TeeTracker(DEFAULT_CONFIG)
                        self.assertIsNone(observe(tr, a, side, "green"))
                        hit = observe(tr, a, side, "green")
                        if defect in (None, "low_contrast", "near_edge"):
                            self.assertEqual(hit, {"type": "tee", "side": side})
                            self.assertTrue(tr.last["fragment"])
                        else:
                            self.assertIsNone(hit)

    def test_muted_pixels_cannot_start_a_patch_visit(self):
        tracker = PatchTracker(DEFAULT_CONFIG)
        a = analyze(muted_frame(), DEFAULT_CONFIG)
        for _ in range(6):
            self.assertIsNone(tracker.update(a))
            self.assertIsNone(tracker.active)


class PatchTeeTests(unittest.TestCase):
    def test_keep_dark_arm_when_local_contrast_only_covers_its_base(self):
        for side in ("left", "right"):
            tr = TeeTracker(DEFAULT_CONFIG)
            a = observation(side=side, defect="dark_tip")
            self.assertIsNone(observe(tr, a, side))
            self.assertEqual(observe(tr, a, side), {"type": "tee", "side": side})

    def test_one_inner_sample_can_overlap_the_arm_on_either_side(self):
        for side in ("left", "right"):
            for scale in (1, 2):
                for edge in ("upper", "lower"):
                    with self.subTest(side=side, scale=scale, edge=edge):
                        tr = TeeTracker(DEFAULT_CONFIG)
                        frames = [observation(edge, side, scale, shift=j) for j in (0, 1, 2)]
                        self.assertIsNone(observe(tr, frames[0], side))
                        self.assertEqual(observe(tr, frames[1], side), {"type":"tee", "side":side})
                        self.assertTrue(tr.last["local_contrast"])
                        self.assertAlmostEqual(tr.last["stem_width_px"], 40*scale)
                        self.assertIsNone(observe(tr, frames[2], side))

    def test_no_inference_through_missing_stem_or_crossing(self):
        for defect in ("no_outer", "gap", "no_flank", "opposite", "cross", "skew_cross",
                       "detached", "straight", "unverified", "both"):
            for side in ("left", "right"):
                with self.subTest(defect=defect, side=side):
                    a = observation("both" if defect == "both" else "upper", side, defect=defect)
                    tr = TeeTracker(DEFAULT_CONFIG)
                    for _ in range(3):
                        self.assertIsNone(observe(tr, a, side))

    def test_consecutive_evidence_must_match_the_approach(self):
        a = observation()
        for side, color in ((None, "blue"), ("right", "blue"), ("left", None), ("left", "green")):
            with self.subTest(side=side, color=color):
                tr = TeeTracker(DEFAULT_CONFIG)
                self.assertIsNone(observe(tr, a))
                self.assertIsNone(observe(tr, a, side, color))
                self.assertIsNone(observe(tr, a))
                self.assertEqual(observe(tr, a), {"type":"tee", "side":"left"})

    def test_single_frame_after_dropout_cannot_confirm(self):
        tr = TeeTracker(DEFAULT_CONFIG)
        for a in (observation(), observation(defect="gap"), observation()):
            self.assertIsNone(observe(tr, a))
        self.assertEqual(observe(tr, observation("lower")), {"type":"tee", "side":"left"})


class PatchTeeRouteTests(unittest.TestCase):
    """Exercise preprocessing, map policy and pivot scheduling using fake pixels."""

    @staticmethod
    def approach():
        path = Path(__file__).resolve().parents[2] / "maps/mat_ssafy_v3.json"
        nav = Navigator(NavMap.load(str(path)), start="N04", hold_at_end=True)
        nav.set_route(["N04", "N05", "D05"])
        nav.on_patch("purple", 0.)
        nav.on_patch("green", 350.)
        log = SimpleNamespace(log=lambda *a, **kw: {"seq": 1}, clock=lambda: 0.)
        runner = ExploreRunner(DEFAULT_CONFIG, log, explorer=nav, speedcal=False)
        runner.odo = 516.7
        runner.junc.lw = 14.
        runner.follow.last_x = 165.
        runner.patch.seed("green")
        runner._poll_policy()
        return runner

    @staticmethod
    def image(kind, shift):
        hsv = np.empty((240, 320, 3), np.uint8)
        hsv[:] = (60, 160, 128)
        hsv[:, 140:180] = (0, 20, 88)
        tape = (0, 20, 40)
        if kind in ("tee", "cross"):
            hsv[155+shift:206+shift, :180] = tape
        if kind == "cross":
            hsv[164+shift:190+shift, 180:] = (0, 20, 88)
        if kind == "fork":
            cv2.line(hsv, (155, 190), (50, 0), tape, 36)
        if kind == "merge":
            cv2.line(hsv, (155, 185), (30, 239), tape, 36)
        return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)

    def test_green_shelf_waits_for_both_frames_and_axle_position(self):
        runner = self.approach()
        runner.step(self.image("tee", 0), .05)
        self.assertIsNone(runner.v_plan)
        runner.step(self.image("tee", 1), .05)
        self.assertEqual(runner.v_plan["side"], "left")
        self.assertEqual(runner.state, "follow")
        self.assertAlmostEqual(runner.v_plan["stop"], 516.7+runner.ctrl_ahead)
        runner.odo = runner.v_plan["stop"]
        runner.step(self.image("straight", 0), .05)
        self.assertEqual((runner.state, runner._piv["kind"]), ("pivot", "spur_in"))

    def test_no_shelf_plan_on_non_tee_pixels(self):
        for kind in ("straight", "fork", "merge", "cross"):
            with self.subTest(kind=kind):
                runner = self.approach()
                for shift in (0, 1, 2):
                    runner.step(self.image(kind, shift), .05)
                    self.assertIsNone(runner.v_plan)
                    self.assertEqual(runner._stop_req["type"], "spur_deadline")

    def test_only_an_established_patch_can_support_a_faded_turn(self):
        for case in ("normal", "seed_only", "mixed", "mixed_muted", "dropout",
                     "opposite", "late", "beyond"):
            with self.subTest(case=case):
                runner = self.approach()
                # With a muted patch the projected axle position must also
                # fit inside the original search window (ends at 610 mm).
                runner.odo = 516.7 if case == "beyond" else 450.
                if case != "seed_only":
                    runner.patch.update(analyze(self.image("straight", 0), DEFAULT_CONFIG))
                if case == "late":
                    runner.odo = runner._stop_req["pos"]
                for j in range(3 if case == "dropout" else 2):
                    defect = "break" if case == "dropout" and j == 1 else case
                    runner.step(muted_frame(defect), .05)
                    if j == 0 or case != "normal":
                        self.assertIsNone(runner.v_plan)
                if case == "normal":
                    self.assertIsNotNone(runner.v_plan)
                    self.assertEqual(runner.v_plan["side"], "left")
                    self.assertEqual(runner.ex.spur["state"], "entering")
                elif case in ("late", "beyond"):
                    self.assertEqual(runner.state, "hold")
                else:
                    self.assertEqual(runner._stop_req["type"], "spur_deadline")
