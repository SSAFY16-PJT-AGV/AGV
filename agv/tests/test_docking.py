"""Shelf alignment and arrival with real controller, simulated camera and no I/O."""
from pathlib import Path
import unittest

import cv2
import numpy as np

from agv.linecam import DEFAULT_CONFIG, analyze, merge_config
from agv.nav import NavMap, Navigator
from agv.runner import ExploreRunner


class Log(object):
    def __init__(self):
        self.events = []

    def log(self, event, odo, **fields):
        self.events.append(fields.get("msg", event))
        return dict(seq=len(self.events))


def scene(x=160, dx=0, start=60, width=32, scale=1, extra=None):
    """A ribbon centered at x on the control row and at x+dx 48px farther."""
    im = np.full((240, 320, 3), 180, np.uint8)
    for y in range(start, 240):
        a = int(round(x + dx * (193-y) / 48.)) - width//2
        im[y, max(0, a):max(0, a+width)] = 20
    if extra is not None:
        im[:, extra-8:extra+8] = 20
    return im.repeat(scale, 0).repeat(scale, 1)


def runner(side="left", config=None):
    path = Path(__file__).resolve().parents[2] / "maps/mat_ssafy_v3.json"
    nav = Navigator(NavMap.load(str(path)), start="N04", hold_at_end=True)
    nav.set_route(["N04", "N05", "D05"])
    nav.on_patch("purple", 0.)
    nav.on_patch("green", 350.)
    nav.spur["side"] = side
    nav._enter_spur("tee", 500.)
    r = ExploreRunner(merge_config(DEFAULT_CONFIG, config or {}), Log(), explorer=nav, speedcal=False)
    r.odo = 500.
    r._poll_policy()
    r.step(scene(), .05)
    assert r.state == "pivot" and r._piv["side"] == side
    r._piv["away"] = True
    r._piv["t"] = 1.
    return r


def approach(r):
    for _ in range(12):
        r.step(scene(start=145), .05)
        if r.state != "pivot":
            break
    assert r.state == "follow"


def to_park(r):
    approach(r)
    for y in (150, 160, 171, 183, 192, 200, 210, 222, 230, 240):
        r.step(scene(start=y), .05)
        if r.state != "follow":
            break
    assert r.state == "park", (r.state, r.log.events)


class ShelfDockingTests(unittest.TestCase):
    def test_in_place_brakes_on_heading_without_centering_or_search_after_stop(self):
        for side in ("left", "right"):
            r = runner(side, {"recover": {"park_at_turn": True, "park_sticker": True}})
            def incoming(x):
                return scene(x=x if side == "left" else 320-x, start=164, width=40)
            for _ in range(4):
                r.step(scene(start=240), .05)
            self.assertNotEqual(r.step(incoming(55), .05), (0., 0.))
            self.assertEqual(r.step(incoming(58), .05), (0., 0.))
            self.assertEqual(r.state, "park")
            self.assertIsNone(r.ex.at_node)
            for _ in range(6):
                self.assertEqual(r.step(scene(start=240), .05), (0., 0.))
            self.assertEqual((r.state, r.odo, r.ex.at_node), ("hold", 500., "D05"))

    def test_in_place_rejects_a_static_or_skewed_fragment(self):
        for dx, inc, extra in ((0, 0, None), (24, 3, None), (0, 3, 180)):
            r = runner(config={"recover": {"park_at_turn": True}})
            for _ in range(4):
                r.step(scene(start=240), .05)
            for i in range(4):
                r.step(scene(x=55+inc*i, start=164, dx=dx, width=40, extra=extra), .05)
            self.assertEqual(r.state, "pivot")
            self.assertIsNone(r.ex.at_node)

    def test_park_at_turn_needs_no_sticker_forward_or_reverse(self):
        for side, dest in (("left", "N08"), ("right", "N04")):
            r = runner(side, {"recover": {"park_at_turn": True, "park_sticker": True}})
            for _ in range(6):
                self.assertEqual(r.step(scene(start=145), .05), (0., 0.))
                if r.state == "park":
                    break
            self.assertEqual(r.state, "park")
            for _ in range(4):
                self.assertEqual(r.step(scene(start=240), .05), (0., 0.))
            self.assertEqual((r.state, r.ex.at_node, r.odo), ("hold", "D05", 500.))
            r.ex.set_route(["D05", "N05", dest])
            self.assertTrue(r.resume())
            self.assertEqual((r.state, r._piv["kind"], r._rev), ("pivot", "spur_out", None))
            for _ in range(8):
                a, b = r.step(scene(start=240), .05)
                self.assertEqual(a, -b)
                self.assertNotEqual(a, 0.)
            a, b = r.step(scene(), .05)  # Two mainline frames confirm rejoin.
            self.assertEqual(a, -b)
            self.assertEqual(r.step(scene(), .05), (0., 0.))
            self.assertEqual((r.state, r.odo), ("follow", 500.))
            self.assertNotIn("spur_out_reverse", r.log.events)

    def test_park_at_turn_cannot_acknowledge_failed_turn(self):
        r = runner(config={"recover": {"park_at_turn": True}})
        r._piv["t"] = r.rc["pivot_timeout_s"]
        self.assertEqual(r.step(scene(start=240), .05), (0., 0.))
        self.assertIsNone(r._parked)
        self.assertIsNone(r.ex.at_node)
        self.assertFalse(r.resume())

    def test_departing_line_does_not_arm_the_return_guard(self):
        for side, sign in (("left", 1), ("right", -1)):
            r = runner(side)
            r._piv.update(away=False, t=.5)
            for img in (scene(160+sign*57), scene(start=240), scene(160-sign*44)):
                r.step(img, .05)
                self.assertEqual(r.state, "pivot")
            approach(r)

    def test_disappearing_tip_can_narrow_inside_previous_band(self):
        r = runner()
        to_park(r)
        r.step(scene(start=225), .05)
        l, h = r.step(scene(x=170, start=225, width=8), .05)
        self.assertGreater(min(l, h), 0.)
        self.assertEqual(r.state, "park")

    def test_partial_tip_at_control_row_is_not_a_second_route(self):
        r = runner()
        approach(r)
        for y in (155, 165, 175, 184):
            r.step(scene(start=y), .05)
        fragment = scene(start=190)
        fragment[190:198, 160:] = 180
        r.step(fragment, .05)
        self.assertEqual(r.state, "follow")
        self.assertNotIn("nav_reached", r.log.events)

    def test_center_approach_brakes_proportionally_and_checks_again(self):
        r = runner()
        r.step(scene(110), .05)
        r.step(scene(143, -2), .05)
        left, right = r.step(scene(154, -2), .05)
        self.assertLess(left, 0.)
        self.assertLess(right, .15)
        self.assertEqual(r.state, "pivot")
        self.assertEqual(r.step(scene(), .05), (0., 0.))
        self.assertEqual(r.state, "pivot")

    def test_repeated_frozen_end_cannot_confirm_travel(self):
        r = runner()
        to_park(r)
        for _ in range(42):
            r.step(scene(start=213), .05)
        self.assertNotIn("nav_reached", r.log.events)
        self.assertEqual(r.hold_reason, "line_lost")

    def test_moving_scene_after_braking_cannot_acknowledge(self):
        r = runner()
        to_park(r)
        r.odo = r._park["target"]
        for k in range(10):
            self.assertEqual(r.step(np.full((240, 320, 3), 130+35*(k%2), np.uint8), .05), (0., 0.))
        self.assertNotIn("nav_reached", r.log.events)

    def test_floor_projection_separates_heading_and_offset(self):
        from agv.docking import turn_pose
        H = np.array([[200., 0., -100.], [0., -200., 260.], [0., 0., 1.]])
        cfg = runner().rc
        for x, dx, accepted in ((160, 0, True), (181, 0, False), (160, 8, False)):
            pose = turn_pose(analyze(scene(x, dx), DEFAULT_CONFIG), cfg, H)
            self.assertEqual(pose.aligned, accepted)
        with self.assertRaises(ValueError):
            runner(config={"geom": {"dock_floor_h": [[0.]*3]*3}})

    def test_sticker_confirmation_requires_one_stable_centered_square(self):
        for points, valid in (([160], True), ([], False), ([85], False), ([115, 160], False)):
            with self.subTest(points=points):
                r = runner(config={"recover": {"park_sticker": True}})
                to_park(r)
                r.odo = r._park["target"]
                im = scene(start=240)
                for x in points:
                    im[90:110, x-10:x+10] = (30, 30, 210)
                for _ in range(6):
                    self.assertEqual(r.step(im, .05), (0., 0.))
                self.assertEqual(r.hold_reason, "nav_hold" if valid else "line_lost")
                self.assertEqual("nav_reached" in r.log.events, valid)

    def test_crossing_the_center_with_inclined_tape_never_completes(self):
        for scale in (1, 2):
            for side, sign in (("left", -1), ("right", 1)):
                with self.subTest(scale=scale, side=side):
                    r = runner(side)
                    for _ in range(4):
                        r.step(scene(160+sign*13, sign*24, scale=scale), .05)
                    self.assertNotIn("spur_in_done", r.log.events)

    def test_ambiguous_and_isolated_rows_cannot_end_pivot(self):
        for img in (scene(start=190), scene(extra=195), scene(width=145)):
            r = runner()
            for _ in range(5):
                r.step(img, .05)
            self.assertNotIn("spur_in_done", r.log.events)

    def test_brake_and_verify_fresh_still_views_before_rejoin(self):
        for side in ("left", "right"):
            r = runner(side)
            for _ in range(2):
                self.assertEqual(r.step(scene(), .05), (0., 0.))
                self.assertEqual(r.state, "pivot")
            approach(r)
            self.assertEqual(r.log.events.count("spur_in_done"), 1)

    def test_timeout_wins_over_new_center_vote(self):
        r = runner()
        r.step(scene(), .05)
        r._piv["t"] = r.rc["pivot_timeout_s"]
        self.assertEqual(r.step(scene(), .05), (0., 0.))
        self.assertNotIn("spur_in_done", r.log.events)
        self.assertFalse(r.resume())

    def test_abrupt_loss_or_lone_remnant_never_grants_arrival(self):
        for first in (scene(start=240), scene(103, start=204), scene(start=226)):
            r = runner()
            approach(r)
            for _ in range(7):
                r.step(scene(), .05)
            for img in [first]+[scene(start=240)]*30:
                self.assertEqual(r.step(img, .05), (0., 0.))
            self.assertNotIn("nav_reached", r.log.events)
            self.assertNotEqual(r.ex.spur["state"], "parked")
            self.assertIsNone(r._parked)
            self.assertEqual(r.hold_reason, "line_lost")
            self.assertFalse(r.resume())

    def test_arrival_waits_for_target_and_stationary_confirmation(self):
        r = runner()
        to_park(r)
        self.assertEqual(r.ex.spur["state"], "entering")
        self.assertNotEqual(r.ex.at_node, "D05")
        self.assertNotIn("nav_reached", r.log.events)
        self.assertLessEqual(r._park["target"], 628.)
        for _ in range(50):
            if r.odo >= r._park["target"]:
                break
            r.step(scene(start=240), .05)
        self.assertEqual(r.step(scene(start=240), .05), (0., 0.))
        self.assertNotIn("nav_reached", r.log.events)
        for _ in range(6):
            r.step(scene(start=240), .05)
        self.assertEqual(r.hold_reason, "nav_hold")
        self.assertEqual(r.ex.at_node, "D05")
        self.assertEqual(r.log.events.count("nav_reached"), 1)
        self.assertIsNotNone(r._parked)

    def test_parking_timeout_cannot_commit_or_resume(self):
        r = runner()
        to_park(r)
        self.assertEqual(r.step(scene(start=240), 3.2), (0., 0.))
        self.assertIsNone(r._parked)
        self.assertNotIn("nav_reached", r.log.events)
        self.assertEqual(r.hold_reason, "line_lost")
        self.assertFalse(r.resume())

    def test_late_camera_update_does_not_authorize_blind_parking(self):
        r = runner()
        to_park(r)
        odo = r.odo
        self.assertEqual(r.step(scene(start=240), .6), (0., 0.))
        self.assertEqual(r.odo, odo)
        self.assertEqual(r.hold_reason, "line_lost")

    def test_live_camera_interval_clipped_at_point_two_is_stale(self):
        # explore.py caps the integration interval at 0.2 seconds.
        for stage in (None, approach, to_park):
            r = runner()
            if stage:
                stage(r)
            frame = scene(start=240) if stage == to_park else scene()
            self.assertEqual(r.step(frame, min(.2, .6)), (0., 0.))
            self.assertEqual(r.hold_reason, "line_lost")
            self.assertNotIn("nav_reached", r.log.events)

    def test_split_with_no_end_cannot_leave_mapped_parking_range(self):
        r = runner()
        r.state = "follow"
        r.decision["kind"] = "split"
        r.odo = 630.
        self.assertEqual(r.step(scene(101), .05), (0., 0.))
        self.assertEqual(r.hold_reason, "line_lost")

    def test_implausible_end_distance_cannot_advance_the_goal(self):
        r = runner()
        approach(r)
        r.odo += 220.
        self.assertEqual(r.step(scene(), .05), (0., 0.))
        self.assertEqual(r.hold_reason, "line_lost")
        self.assertNotIn("nav_reached", r.log.events)

    def test_static_low_contrast_and_sudden_blackout_fail_closed(self):
        for level in (0, 255):
            r = runner()
            to_park(r)
            r.odo = r._park["target"]
            for _ in range(4):
                self.assertEqual(r.step(np.full((240, 320, 3), level, np.uint8), .05), (0., 0.))
            self.assertEqual(r.hold_reason, "line_lost")
            self.assertNotIn("nav_reached", r.log.events)

    def test_conflicting_final_observation_cancels_parking(self):
        r = runner()
        to_park(r)
        r.odo = r._park["target"]
        for _ in range(6):
            self.assertEqual(r.step(scene(108), .05), (0., 0.))
        self.assertNotIn("nav_reached", r.log.events)
        self.assertIsNone(r._parked)
