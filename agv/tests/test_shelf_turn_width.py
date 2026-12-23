"""Replay the D05 approach with measured scan rows. No camera or motor access."""
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np

from agv.linecam import Analysis, DEFAULT_CONFIG, TeeTracker
from agv.nav import NavMap, Navigator
from agv.runner import ExploreRunner


class Log:
    def clock(self):
        return 0.

    def log(self, *args, **kwargs):
        return {"seq": 1}


# Physical-1, frames 4351 and 4352. Last seven rows include both
# verification rows and the control row. Coordinates are inclusive.
BARS = (
    [[(131, 169)], [(0, 83), (128, 168)], [(0, 171)], [(0, 167)],
     [(40, 172)], [(129, 173)], [(129, 170)]],
    [[(131, 168)], [(0, 47), (131, 170)], [(0, 99), (105, 170)], [(0, 170)],
     [(16, 171)], [(69, 172)], [(129, 172)]],
)


def scan(rows, mirror=False):
    a = Analysis()
    a.w, a.h, a.ctrl_idx = 320, 240, 10
    for i, runs in enumerate([[(134, 167)]] * 7 + rows):
        if mirror:
            runs = [(319-b, 319-x) for x, b in reversed(runs)]
        a.raw.append(runs)
        a.rows.append((72+12*i, [(x+b)/2. for x, b in runs]))
        a.widths.append([b-x+1 for x, b in runs])
    a.raw_all = a.raw
    return a


def approach(goal="D05"):
    m = NavMap.load(str(Path(__file__).resolve().parents[2]/"maps/mat_ssafy_v3.json"))
    nav = Navigator(m, start="N04", goal=goal, hold_at_end=True)
    nav.set_route(["N04", "N05", goal])
    nav.on_patch("purple", 0)
    nav.on_patch("green", 350)
    runner = ExploreRunner(DEFAULT_CONFIG, Log(), explorer=nav, speedcal=False)
    runner.odo = 350.
    runner.junc.lw = 14.045
    runner.follow.last_x = 165.
    runner._poll_policy()
    return runner


def advance(runner, a):
    with patch("agv.runner.analyze", return_value=a):
        runner.step(np.zeros((240, 320, 3), np.uint8), .05)


def reflected_tee():
    # The vertical tape is below its coloured neighbours' value, but
    # above the frame-wide dark threshold. A sloped arm touches the edge.
    a = scan([[(0, 54), (137, 160)], [(0, 125)], [(0, 170)],
              [(0, 171)], [(48, 171)], [(135, 147)], []])
    s = np.full((108, 320), 142, dtype=np.uint8)
    v = np.full_like(s, 96)
    s[:, 130:172], v[:, 130:172] = 24, 62
    s[35:76, :172], v[35:76, :172] = 24, 36
    a.mat_v, a.v_max = 91., 49.
    a.patch_roi = (np.zeros_like(s), s, v)
    a.patch_fracs = {"green": .5}
    return a


class ShelfTurnWidth(unittest.TestCase):
    def test_reflected_tape_requires_two_observations_and_active_parent(self):
        for invalid in ("wrong", "two", "gap", "no_shoulder", "bright", "opposite", "none"):
            with self.subTest(invalid=invalid):
                r = approach()
                r.odo = 516.7
                r.patch.seed("green")
                for i in range(2):
                    a = reflected_tee()
                    _, s, v = a.patch_roi
                    if invalid == "wrong":
                        a.patch_fracs = {"orange": .5}
                    if invalid == "two":
                        a.patch_fracs["orange"] = .4
                    if invalid == "gap":
                        s[80:90, :] = 140
                    if invalid == "no_shoulder":
                        s[80:, 172:] = 20
                    if invalid == "bright":
                        v[80:, 130:172] = 120
                    if invalid == "opposite":
                        a.raw[a.ctrl_idx] = [(130,319)]
                    advance(r, a)
                    if i == 0 or invalid != "none":
                        self.assertIsNone(r.v_plan)
                if invalid == "none":
                    self.assertEqual(r.v_plan["side"], "left")

    def test_mirrored_approach_only_recovers_when_right_turn_is_requested(self):
        for expected in (None, "left", "right"):
            with self.subTest(expected=expected):
                tracker = TeeTracker(DEFAULT_CONFIG)
                hits = [tracker.update(scan(frame, mirror=True), 154., 14.045, expected)
                        for frame in BARS]
                self.assertIsNone(hits[0])
                if expected == "right":
                    self.assertEqual(hits[1], {"type": "tee", "side": "right"})
                else:
                    self.assertIsNone(hits[1])

    def test_confirmed_on_parent_before_deadline_keeps_projected_turn_center(self):
        r = approach()
        # D05 sighting at patch +166.7, projected axle turn at +282.7.
        r.odo = 516.7
        r.patch.seed("green")
        for frame in BARS:
            a = scan(frame)
            a.patch_fracs = {"green": .48}
            advance(r, a)
        self.assertEqual(r.ex.spur["state"], "entering")
        self.assertAlmostEqual(r.v_plan["stop"], 632.7, places=1)
        self.assertEqual(r.state, "follow")
        r.odo = 632.7
        advance(r, scan([[(130, 170)]]*7))
        self.assertEqual((r.state, r._piv["side"], r._piv["kind"]), ("pivot", "left", "spur_in"))

    def test_late_or_unverified_tee_does_not_cancel_search_stop(self):
        for pos, visible in ((516.7, {}), (516.7, {"orange": .48}),
                             (516.7, {"green": .48, "orange": .48}), (606., {"green": .48})):
            with self.subTest(pos=pos, visible=visible):
                r = approach()
                r.odo = pos
                r.patch.seed("green")
                for frame in BARS:
                    a = scan(frame)
                    a.patch_fracs = visible
                    advance(r, a)
                self.assertIsNone(r.v_plan)
                r.odo = 610.
                advance(r, scan([[(130, 170)]]*7))
                self.assertEqual(r.state, "hold")
                self.assertIn(r.hold_reason, ("nav_spur_missed", "nav_off_route"))

    def test_observed_left_tee_before_deadline_plans_shelf_pivot(self):
        r = approach()
        advance(r, scan(BARS[0]))
        self.assertIsNone(r.v_plan)
        advance(r, scan(BARS[1]))
        self.assertEqual(r.ex.spur["state"], "entering")
        self.assertEqual((r.v_plan["kind"], r.v_plan["side"]), ("spur_in", "left"))
        self.assertIsNone(r._stop_req)
        self.assertAlmostEqual(r.junc.lw, 14.045)

    def test_missing_or_wrong_branch_keeps_deadline_stop(self):
        for invalid in ("missing", "split", "both", "opposite", "disconnected", "inconsistent"):
            with self.subTest(invalid=invalid):
                r = approach()
                for frame in BARS:
                    rows = list(frame)
                    if invalid == "missing":
                        rows[-1] = []
                    if invalid == "split":
                        rows[0] = [(60, 95), (131, 169)]
                    if invalid == "both":
                        rows[3] = [(0, 319)]
                    if invalid == "disconnected":
                        rows[4] = [(5, 50)]
                    if invalid == "inconsistent":
                        rows[-1] = [(105, 184)]
                    advance(r, scan(rows, invalid == "opposite"))
                self.assertIsNone(r.v_plan)
                self.assertEqual(r._stop_req["type"], "spur_deadline")

    def test_same_tee_is_not_a_requested_turn_when_passing(self):
        r = approach("N08")
        for frame in BARS:
            advance(r, scan(frame))
        self.assertIsNone(r.ex.spur)
        self.assertIsNone(r.v_plan)
