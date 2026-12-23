"""Offline tests for the opt-in, open-loop shelf turn; no hardware."""
import unittest
from unittest.mock import patch
from pathlib import Path

import cv2

from agv.linecam import DEFAULT_CONFIG, merge_config
from agv.nav import NavMap, Navigator
from agv.robotcfg import resolve
from agv.runner import ExploreRunner
from agv.tests.test_docking import Log
from agv.tests.test_docking import runner, scene
from agv.tests.test_tee_axle import approaching, stripe
from agv.tests import test_tee_contrast
from agv.tests.test_tee_surface import view


def timed_runner(side):
    r = runner(side, {"recover": {"park_at_turn": True}})
    r.stall.c["enabled"] = False
    r._piv.update(t=0., timed_s=.2, timed_elapsed=0., timed_started=False)
    return r


def configured_approach():
    r = test_tee_contrast.PatchTeeRouteTests.approach()
    r.rc.update(park_at_turn=True, dock_timed_turn_s={"left": 4.57})
    r.cfg = merge_config(r.cfg, {"geom": {"tee_patch_length_mm": 160.}})
    r.odo = 450.
    r.junc.lw = 29.
    for shift in (0, 6):
        r.step(cv2.cvtColor(view(shift=shift).hsv, cv2.COLOR_HSV2BGR), .05)
    return r


class TimedShelfTurnTests(unittest.TestCase):
    def test_physical_one_shelf_left_turn_uses_field_calibration(self):
        cfg = resolve(robot="physical-1").cfg
        path = Path(__file__).resolve().parents[2] / "maps/mat_ssafy_v3.json"
        nav = Navigator(NavMap.load(str(path)), start="N04", hold_at_end=True)
        nav.set_route(["N04", "N05", "D05"])
        nav.on_patch("purple", 0.)
        nav.on_patch("green", 350.)
        log = Log()
        log.clock = lambda: 0.
        r = ExploreRunner(cfg, log, explorer=nav, speedcal=False)
        r.odo, r.junc.lw, r.follow.last_x = 450., 29., 165.
        r.patch.seed("green")
        r._poll_policy()
        for shift in (0, 6):
            r.step(cv2.cvtColor(view(shift=shift).hsv, cv2.COLOR_HSV2BGR), .05)
        axle = r.v_plan["axle"]
        self.assertEqual(axle.advance_mm, 10.)
        self.assertEqual(axle.ahead - axle.half - axle.advance_mm, 26.)
        for i in range(80):
            r.step(stripe(18+4*i), .05)
            if r.state == "pivot":
                break
        self.assertEqual(r.state, "pivot")
        self.assertEqual(r._piv["side"], "left")
        self.assertEqual(r._piv["timed_s"], 6.8)
        self.assertEqual(r.step(scene(start=240), .05), (-.22, .22))

    def test_opt_in_plan_uses_full_patch_center_approach(self):
        r = configured_approach()
        axle = r.v_plan["axle"]
        self.assertTrue(axle.pivot_in_place)
        for i in range(80):
            r.step(stripe(18+4*i), .05)
            if r.state == "pivot":
                break
        self.assertEqual(r.state, "pivot")
        self.assertEqual(axle.arc, 0.)
        self.assertEqual(r._piv["timed_s"], 4.57)
        self.assertGreaterEqual(r.odo, axle.stop)

    def test_unconfigured_side_stops_before_turn(self):
        r = configured_approach()
        axle = r.v_plan["axle"]
        for i in range(80):
            r.step(stripe(18+4*i), .05)
            if axle.stop is not None and r.odo >= axle.stop:
                break
        self.assertEqual(r.state, "follow")
        r.v_plan["side"] = "right"
        self.assertEqual(r.step(stripe(18+4*(i+1)), .05), (0., 0.))
        self.assertEqual(r.state, "hold")
        self.assertIsNone(r.ex.at_node)

    def test_patch_center_approach_reserves_no_translation_for_pivot(self):
        legacy, centered = approaching(), approaching()
        centered.v_plan["axle"].pivot_in_place = True
        for i in range(55):
            frame = stripe(18+4*i)
            legacy.step(frame, .05)
            centered.step(frame, .05)
            if centered.v_plan["axle"].stop is not None:
                break
        a, b = legacy.v_plan["axle"], centered.v_plan["axle"]
        self.assertGreater(a.arc, 0.)
        self.assertEqual(b.arc, 0.)
        self.assertGreater(b.stop, a.stop)
        for i in range(i+1, 80):
            left, right = centered.step(stripe(18+4*i), .05)
            if centered.state == "pivot":
                break
        self.assertEqual(centered.state, "pivot")
        self.assertEqual((left, right), (0., 0.))

    def test_rotation_is_timed_from_first_command_and_ignores_shelf_stripe(self):
        for side, expected in (("left", (-.22, .22)), ("right", (.22, -.22))):
            r = timed_runner(side)
            with patch("agv.docking.turn_pose", side_effect=AssertionError("line used")), \
                    patch("agv.docking.turn_heading", side_effect=AssertionError("line used")):
                for i in range(4):
                    self.assertEqual(r.step(scene(start=240), .05), expected)
                    self.assertEqual(r.state, "pivot")
                self.assertEqual(r.step(scene(start=240), .05), (0., 0.))
                self.assertEqual(r.state, "park")
                self.assertIn("timed_turn_elapsed", r.log.events)
                self.assertIsNone(r.ex.at_node)
                self.assertEqual(r.step(scene(start=240), .05), (0., 0.))
                self.assertEqual(r.ex.at_node, "D05")

    def test_fault_during_timed_turn_does_not_acknowledge_arrival(self):
        for fault in ("stale", "stall", "changed_goal"):
            r = timed_runner("left")
            self.assertNotEqual(r.step(scene(start=240), .05), (0., 0.))
            if fault == "stall":
                r.stall.stalled = True
            if fault == "changed_goal":
                r.decision["at_turn"] = "D04"
            cmd = r.step(scene(start=240), .2 if fault == "stale" else .05)
            self.assertEqual(cmd, (0., 0.))
            self.assertEqual(r.state, "hold", fault)
            self.assertIsNone(r.ex.at_node)
            self.assertNotIn("timed_turn_elapsed", r.log.events)
            self.assertFalse(r.resume())

    def test_configuration_rejects_invalid_times(self):
        for times in ({}, {"left": 1., "right": 0.},
                      {"left": 1., "right": float("nan")},
                      {"left": 1., "right": 8.}, {"left": True, "right": 1.},
                      {"unknown": 1.}):
            with self.assertRaises(ValueError):
                runner(config={"recover": {"park_at_turn": True, "dock_timed_turn_s": times}})
        with self.assertRaises(ValueError):
            runner(config={"recover": {"dock_timed_turn_s": {"left": 4.57}}})

    def test_enabled_mode_cannot_pivot_without_patch_center_reference(self):
        path = Path(__file__).resolve().parents[2] / "maps/mat_ssafy_v3.json"
        nav = Navigator(NavMap.load(str(path)), start="N04", hold_at_end=True)
        nav.set_route(["N04", "N05", "D05"])
        nav.on_patch("purple", 0.)
        nav.on_patch("green", 350.)
        nav._enter_spur("tee", 500.)
        cfg = merge_config(DEFAULT_CONFIG, {"recover": {"park_at_turn": True,
                           "dock_timed_turn_s": {"left": 1., "right": 1.}}})
        r = ExploreRunner(cfg, Log(), explorer=nav, speedcal=False)
        r.odo = 500.
        r._poll_policy()
        self.assertEqual(r.step(scene(), .05), (0., 0.))
        self.assertEqual(r.state, "hold")
        self.assertIsNone(nav.at_node)


if __name__ == "__main__":
    unittest.main()
