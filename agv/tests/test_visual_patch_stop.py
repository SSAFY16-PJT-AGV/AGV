"""Exercise mapped destination stops with synthetic BGR frames and no devices."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import numpy as np

from agv import robotcfg
from agv.link.controller import LinkController
from agv.nav import NavMap, Navigator
from agv.runner import ExploreRunner


MAP = Path(__file__).resolve().parents[2] / "maps" / "mat_ssafy_v3.json"
ZERO = (0., 0.)


def frame(index, top=None, color=(35, 195, 235)):
    image = np.full((240, 320, 3), (222, 232, 240), np.uint8)
    if top is not None:
        image[top:, 105:215] = color
    image[:, 151:170] = (28, 28, 28)
    image[20, 20] = (index, 120, 110)
    return image


def runner(hold=False, robot="physical-2", enabled=True, target="N06", release=False, offset=0, start="N06"):
    cfg = robotcfg.resolve(robot="physical-2").cfg
    cfg["patch"]["stop_on_exit"] = enabled
    cfg["patch"]["exit_offset_mm"] = offset
    nav = Navigator(NavMap.load(str(MAP)), start=start, hold_at_end=hold)
    if release:
        nav.set_route(["N08", "N06", "D06"], release="N06")
    else:
        nav.set_goal(target)
    log = Mock(clock=lambda: 0., log=Mock(return_value={"seq": 1}))
    return ExploreRunner(cfg, log, explorer=nav, robot_id=robot)


class VisualPatchStop(unittest.TestCase):
    def approach(self, r):
        # PatchTracker first identifies a destination. Only then is the
        # visual exit detector armed and its stationary baseline collected.
        for i in range(2):
            self.assertTrue(all(r.step(frame(i, 145), .05)))
        for i in (2, 3):
            self.assertEqual(r.step(frame(i, 145), .05), ZERO)
            self.assertEqual(r.state, "follow")
        for i, y in enumerate((145, 155, 168, 180, 192, 205, 216, 225, 231), 4):
            self.assertTrue(all(r.step(frame(i, y), .05)), (y, r.hold_reason))
        self.assertLess(r.odo, r._stop_req["pos"])

    def test_goal_and_release_wait_for_five_stopped_frames(self):
        for hold, release, suppressed in ((False, False, False), (True, False, True),
                                          (False, True, False)):
            with self.subTest(hold=hold, release=release, suppressed=suppressed):
                r = runner(hold=hold, release=release)
                if suppressed:
                    r.suppress_until = 1000.
                self.approach(r)
                position = r.odo
                for i in range(4):
                    self.assertEqual(r.step(frame(i), .05), ZERO)
                    self.assertEqual((r.state, r.finished), ("follow", False))
                    self.assertEqual(r._stop_req["node"], "N06")
                self.assertEqual(r.step(frame(4), .05), ZERO)
                self.assertEqual(r.odo, position)
                self.assertIsNone(r._stop_req)
                if hold or release:
                    self.assertEqual((r.state, r.hold_reason), ("hold", "nav_hold"))
                    self.assertTrue(r.ex.holds_for("N06"))
                else:
                    self.assertEqual((r.finished, r.finish_reason), (True, "nav_arrived"))

    def assert_fault(self, r):
        self.assertEqual((r.state, r.hold_reason), ("hold", "nav_off_route"))
        self.assertFalse(r.finished)
        self.assertFalse(r.ex.holds_for("N06"))
        self.assertFalse(r.resume())
        self.assertEqual(r.step(frame(98, 145), .05), ZERO)
        self.assertEqual(r._sent, ZERO)
        c = LinkController.__new__(LinkController)
        c.book = SimpleNamespace(current={"order_id": "t", "seq": 1, "released_until": "N06"})
        c.runner, c.nav = r, r.ex
        c._stopped, c._route_hold = set(), False
        c.error = c._reconcile = None
        c._note = Mock()
        c._watch_stop()
        self.assertEqual(c.error, "nav_off_route")
        self.assertFalse(c._stopped)

    def test_bad_frame_and_reappearance_do_not_restart(self):
        for bad in (frame(50), frame(51, 225), None, frame(52, 145, (40, 40, 200))):
            r = runner(hold=True)
            self.approach(r)
            self.assertEqual(r.step(frame(50), .05), ZERO)
            self.assertEqual(r.step(bad, .05), ZERO)
            self.assert_fault(r)

    def test_offset_only_after_five_exit_frames_and_without_early_arrival(self):
        r = runner(hold=True, offset=75)
        self.approach(r)
        start = r.odo
        for i in range(5):
            self.assertEqual(r.step(frame(i), .05), ZERO)
            self.assertEqual(r.state, "follow")
            self.assertEqual(r.odo, start)
        for i in range(5,16):
            cmd = r.step(frame(i), .05)
            if r.state == "hold":
                self.assertEqual(cmd, ZERO)
                break
            self.assertTrue(all(0. < v <= .4 for v in cmd))
        self.assertEqual((r.state,r.hold_reason), ("hold","nav_hold"))
        self.assertAlmostEqual(r.odo - start,75.,delta=1.)
        self.assertIsNone(r._exit_advance)

    def test_offset_requires_fresh_clear_straight_and_configured_distance(self):
        for v in (76, float('nan'), -1, '75', True):
            r = runner(hold=True, offset=v)
            self.approach(r)
            for i in range(5):
                self.assertEqual(r.step(frame(i),.05),ZERO)
            self.assert_fault(r)
        for img in (frame(4), frame(99,150), np.zeros_like(frame(5))):
            r = runner(hold=True, offset=75)
            self.approach(r)
            for i in range(5):
                r.step(frame(i),.05)
            self.assertEqual(r.step(img,.05), ZERO)
            self.assert_fault(r)

    def test_earlier_distance_limit_is_never_an_arrival(self):
        for pos in (None, -80., -79.):
            r = runner(hold=True)
            r.ex._request_stop(pos, "N06")  # 80 mm offset
            r.policy_changed()
            for i in range(3):
                self.assertEqual(r.step(frame(i, 200), .05), ZERO)
            self.assertEqual(r.odo, 0.)
            self.assert_fault(r)

    def test_tracking_refuses_stall_stale_time_lost_line_or_excess_output(self):
        for fault in ("stall", "timeout", "line", "left", "right", "reverse"):
            with self.subTest(fault=fault):
                r = runner(hold=True)
                r.ex._request_stop(200., "N06")
                r.policy_changed()
                self.assertEqual(r.step(frame(0, 200), .05), ZERO)
                self.assertEqual(r.step(frame(1, 200), .05), ZERO)
                if fault == "stall":
                    r.stall.update = Mock(return_value=1.3)
                    r.stall.stalled = True
                elif fault == "line":
                    r.follow.target = Mock(return_value=None)
                elif fault != "timeout":
                    cmd = {"left": (.451, .2), "right": (.2, .46), "reverse": (-.2, .3)}
                    r.follow.command = Mock(return_value=cmd[fault])
                self.assertEqual(r.step(frame(2, 200), .15 if fault == "timeout" else .05), ZERO)
                self.assertEqual(r.odo, 0.)
                self.assert_fault(r)

    def test_stop_at_distance_during_stationary_proof_fails_closed(self):
        r = runner(hold=True)
        self.approach(r)
        for i in range(4):
            self.assertEqual(r.step(frame(i), .05), ZERO)
        r.odo = r._stop_req["pos"]
        self.assertEqual(r.step(frame(4), .05), ZERO)
        self.assert_fault(r)

    def test_interrupted_camera_proof_cannot_complete_on_late_frames(self):
        r = runner(hold=True)
        self.approach(r)
        self.assertEqual(r.step(frame(50), .05), ZERO)
        self.assertTrue(r.hold("link_lost"))
        for i in range(5):
            self.assertEqual(r.step(frame(i), .05), ZERO)
        self.assertEqual((r.state, r.hold_reason), ("hold", "link_lost"))
        self.assertFalse(r.ex.holds_for("N06"))
        self.assertIsNone(r._patch_exit)

    def test_conflicting_turn_or_earlier_request_cannot_start(self):
        for conflict in ("uturn", "enter_spur", "pivot", "earlier"):
            r = runner(hold=True)
            if conflict == "earlier":
                r._stop_req = {"pos": 5., "reason": "nav_hold", "node": "J02", "hold": True}
            r.ex._request_stop(200., "N06")
            r.policy_changed()
            if conflict == "pivot":
                r.v_plan = {"side": "left", "stop": 0.}
            elif conflict != "earlier":
                r.ex._stop = {"type": conflict, "side": "right", "pos": 0.}
                r.policy_changed()
            self.assertEqual(r.step(frame(0), .05), ZERO)
            self.assert_fault(r)

    def test_all_and_only_mapped_n_stops_use_their_own_color(self):
        for i in range(1, 9):
            node = "N%02d" % i
            r = runner(target=node)
            r.ex._request_stop(100., node)
            r.policy_changed()
            self.assertEqual(r._patch_exit.color, r.ex.m.nodes[node]["color"])
        for node in ("D06", "J02"):
            r = runner(target=node)
            r.ex._request_stop(100., node)
            r.policy_changed()
            self.assertIsNone(r._patch_exit)
        r = runner(target="D06")
        for i in range(3):
            r.step(frame(i, 145), .05)
        self.assertEqual(r._stop_req["type"], "spur_deadline")
        self.assertIsNone(r._patch_exit)

    def test_other_robot_disabled_and_explicit_errors_use_original_policy(self):
        for robot, enabled in (("physical-1", True), ("physical-2", False), ("physical-2", 1)):
            r = runner(robot=robot, enabled=enabled)
            r.ex._request_stop(0., "N06")
            r.policy_changed()
            r.odo = r._stop_req["pos"]
            self.assertEqual(r.step(frame(1), .05), ZERO)
            self.assertEqual(r.finish_reason, "nav_arrived")
        r = runner(hold=True)
        r.ex._request_stop(100., "N06")
        r.policy_changed()
        r.ex._request_stop(None, "N06", "nav_gave_up")
        r.policy_changed()
        self.assertEqual((r.state, r.hold_reason), ("hold", "nav_gave_up"))
        self.assertIsNone(r._patch_exit)


if __name__ == "__main__":
    unittest.main()
