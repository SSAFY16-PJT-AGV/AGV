"""Regression tests for junction observations spanning navigation transitions."""
import json
from pathlib import Path
import unittest

from agv.linecam import DEFAULT_CONFIG, JunctionTracker
from agv.nav import Navigator, NavMap
from agv.nav.navmap import FWD, REV
from agv.tests.test_junction_geometry import pair, plain


class PostTurnTests(unittest.TestCase):
    def test_suppressed_pair_must_still_be_opening_when_tracking_resumes(self):
        for mirror in (False, True):
            for continued in (False, True):
                with self.subTest(mirror=mirror, continued=continued):
                    tracker = JunctionTracker(DEFAULT_CONFIG)
                    tracker.update(plain())
                    for gap in (44, 50, 56):
                        tracker.update(pair(gap, 5, mirror))
                        tracker.reset(keep_opening=True)
                        self.assertFalse(tracker.active)
                    # If the pair vanishes entirely in the suppressed interval,
                    # a route preference alone must never report a split.
                    follow = [pair(62, 5, mirror), pair(68, 5, mirror)] if continued else []
                    events = [e["type"] for a in follow + [plain()] * 3
                              for e in tracker.update(a)]
                    self.assertEqual(events, ["split"] if continued else [])


class DeferredMergeTests(unittest.TestCase):
    def arm(self, direction=FWD):
        raw = json.loads((Path(__file__).resolve().parents[2] / "maps/mat_ssafy_v3.json").read_bytes())
        route = (["N01", "J02", "J03", "N04", "D04"] if direction == FWD else
                 ["N04", "J03", "J02", "N01", "D01"])
        nav = Navigator(NavMap(raw), start=route[0], start_dir=direction, hold_at_end=True)
        nav.set_route(route)
        nav.on_patch(nav.m.nodes[route[0]]["color"], 125.)
        nav.on_split("left" if direction == FWD else "right", 471.49)
        nav.on_patch(nav.m.nodes[route[-2]]["color"], 1097.39)
        deadline = nav.pop_stop()
        self.assertEqual(deadline["type"], "spur_deadline")
        return nav, deadline

    def test_delayed_incoming_merge_still_requires_the_shelf_tee(self):
        for direction in (FWD, REV):
            with self.subTest(direction=direction):
                nav, deadline = self.arm(direction)
                # The merge detector commits after the patch but measured it earlier.
                nav.on_merge(1094.97)
                self.assertIsNone(nav.pop_stop())
                self.assertEqual(nav.spur["state"], "armed")
                self.assertEqual(nav.where()["last_node"], deadline["node"])
                nav.on_tee(1140., side=nav.spur["side"])
                self.assertEqual(nav.pop_stop()["type"], "enter_spur")

    def test_missing_or_contradictory_incoming_edge_cannot_excuse_a_deviation(self):
        for came in (None, "unknown-edge", "E1"):
            with self.subTest(came=came):
                nav, _ = self.arm()
                nav.hyps = [h._replace(came=came) for h in nav.hyps]
                nav.on_merge(1094.97)
                self.assertEqual(nav.pop_stop()["reason"], "nav_off_route")

    def test_delayed_merge_does_not_extend_the_existing_deadline(self):
        nav, deadline = self.arm()
        nav.on_merge(1094.97)
        self.assertIsNone(nav.pop_stop())
        nav.on_merge(deadline["pos"])
        self.assertEqual(nav.pop_stop()["reason"], "nav_off_route")
