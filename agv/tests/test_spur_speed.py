"""Destination-only approach speed, with synthetic camera input and no motors."""
import unittest
from unittest.mock import patch

import numpy as np

from agv.linecam import merge_config
from agv.tests import test_shelf_turn_width as shelf


def follow(runner, center=160, dt=.05):
    a = shelf.scan([[(center-7, center+7)]] * 7)
    with patch("agv.runner.analyze", return_value=a):
        return runner.step(np.zeros((240, 320, 3), np.uint8), dt)


class SpurSpeedTests(unittest.TestCase):
    def test_merge_window_is_not_stretched_while_waiting_for_confirmation(self):
        r = shelf.approach()
        r.pending = {"odo": r.odo}
        self.assertAlmostEqual(sum(follow(r))/2, r.cfg["follow"]["base_speed"])
        r.pending = None
        self.assertLess(sum(follow(r))/2, r.cfg["follow"]["base_speed"])

    def test_reflected_stem_cannot_order_a_turn_or_consume_a_later_tee(self):
        for mirror in (False, True):
            with self.subTest(mirror=mirror):
                r = shelf.approach()
                r.junc.lw = 47.
                for gap in (26, 29, 32):
                    rows = [[(140, 158), (140+gap+i, 150+gap+i)]
                            for i in (5, 4, 3, 0, -4)] + [[(138, 189)]]*2
                    shelf.advance(r, shelf.scan(rows, mirror))
                self.assertIsNone(r.choice)
                self.assertIsNone(r.decision)
                self.assertEqual(r.ex.spur["state"], "armed")
                self.assertEqual(r._stop_req["type"], "spur_deadline")
                for _ in range(3):
                    follow(r)
                self.assertEqual(r.ex.spur["state"], "armed")
                r.junc.lw = 14.
                for rows in shelf.BARS:
                    shelf.advance(r, shelf.scan(rows))
                self.assertEqual(r.v_plan["kind"], "spur_in")

    def test_reflected_stem_meeting_a_short_bar_is_not_a_fork(self):
        # The two components appear to diverge, but one suddenly becomes
        # the entire transverse bar instead of continuing into a branch.
        r = shelf.approach()
        r.junc.lw = 49.
        for gap in (170, 173, 175):
            rows = [[(86, 155), (165, 183)], [(84, 157), (173, 184)],
                    [(82, 157), (176, 185)], [(138, 158), (172, 184)],
                    [(137, 158), (gap, 186)], [(136, 185)], [(136, 186)], [(135, 187)]]
            a = shelf.scan(rows)
            a.ctrl_idx = len(a.rows)-4
            shelf.advance(r, a)
        self.assertEqual(r.ex.spur["state"], "armed")
        self.assertIsNone(r.choice)
        self.assertEqual(r._stop_req["type"], "spur_deadline")

    def test_real_diverging_branches_need_the_requested_side(self):
        for mirror in (False, True):
            with self.subTest(mirror=mirror):
                r = shelf.approach()
                r.junc.lw = 32.
                for gap in (39, 45, 50):
                    rows = [[(181-gap-9*i, 213-gap-9*i), (181, 213)]
                            for i in (4, 3, 2, 1, 0, -1, -2)] + [[(138, 211)]]
                    a = shelf.scan(rows, mirror)
                    a.ctrl_idx = len(a.rows)-4
                    shelf.advance(r, a)
                self.assertEqual(r.ex.spur["state"], "armed" if mirror else "entering")
                self.assertEqual(r.choice, None if mirror else "left")

    def test_unconfirmed_vee_does_not_choose_a_destination(self):
        r = shelf.approach()
        r._on_vee({"side": "right"})
        self.assertEqual(r.ex.spur["state"], "armed")
        self.assertIsNone(r.v_plan)

    def test_limit_applies_on_destination_approach_and_keeps_curvature(self):
        for x in (138, 160, 182):
            with self.subTest(x=x):
                through = shelf.approach("N08")
                entering = shelf.approach()
                normal = follow(through, x)
                if x == 160:
                    self.assertAlmostEqual(sum(normal)/2, through.cfg["follow"]["base_speed"])
                start = entering.odo
                limited = follow(entering, x)
                self.assertLess(sum(limited), sum(normal))
                self.assertAlmostEqual(limited[0]*normal[1], limited[1]*normal[0])
                self.assertEqual(entering.last_cmd, limited)
                du = .05*sum(limited)/2/entering.cfg["follow"]["base_speed"]
                self.assertAlmostEqual(entering.u, du)
                self.assertAlmostEqual(entering.odo-start, entering.speed_mm_s*du)

    def test_keep_limit_until_axle_arrives_then_stop_for_pivot(self):
        r = shelf.approach()
        for rows in shelf.BARS:
            shelf.advance(r, shelf.scan(rows))
        self.assertEqual(r.v_plan["kind"], "spur_in")
        self.assertIsNone(r._stop_req)
        self.assertAlmostEqual(sum(follow(r))/2, r.rc["spur_approach_speed"])
        r.odo = r.v_plan["stop"]
        self.assertEqual(follow(r), (0., 0.))
        self.assertEqual(r.state, "pivot")

    def test_boost_cannot_override_limit_or_extend_deadline(self):
        r = shelf.approach()
        limit = r._stop_req["pos"]
        with patch.object(r.stall, "update", return_value=1.8):
            self.assertAlmostEqual(sum(follow(r))/2, r.rc["spur_approach_speed"])
            self.assertEqual(r._stop_req["pos"], limit)
            r.odo = limit
            self.assertEqual(follow(r), (0., 0.))
        self.assertEqual((r.state, r.hold_reason), ("hold", "nav_spur_missed"))

    def test_lower_command_and_configured_inner_track_floor_are_preserved(self):
        for base, minimum in ((.14, 0.), (.3, .24)):
            with self.subTest(base=base, minimum=minimum):
                r = shelf.approach()
                r.cfg = merge_config(r.cfg, {"follow": {"base_speed": base, "min_track": minimum}})
                r.follow.c = r.cfg["follow"]
                self.assertAlmostEqual(sum(follow(r))/2, base if not minimum else minimum)

    def test_lost_tape_does_not_restart_or_extend_timeout(self):
        r = shelf.approach()
        follow(r)
        empty = np.full((240, 320, 3), 180, np.uint8)
        for _ in range(8):
            cmd = r.step(empty, .125)
        self.assertEqual(cmd, (0., 0.))
        self.assertEqual(r.finish_reason, "line_lost")
        self.assertAlmostEqual(r.lost_s, r.cfg["follow"]["lost_timeout_s"])
