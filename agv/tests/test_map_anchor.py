# -*- coding: utf-8 -*-
"""지도 위치와 선 추종 상태를 따로 유지하는지 확인한다."""
import os
import unittest

from agv.nav import NavMap, Navigator


class MapAnchorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = NavMap.load(os.path.join(os.path.dirname(__file__), "..", "..",
                                         "maps", "mat_ssafy_v3.json"))

    def test_same_patch_after_merge_does_not_reset_edge_or_odometer(self):
        # 037에서 J03 합류 후 같은 패치 관측 두 건이 약 2.3초 간격으로 들어왔다.
        nav = Navigator(self.m, start="N01")
        nav.set_route(["N01", "J02", "J03", "N04", "N05"])
        nav.on_patch("orange", 0)
        nav.on_split("left", 2000)
        nav.on_merge(4274.0)
        nav.on_patch("purple", 4346.1)
        nav.on_patch("purple", 4651.4)
        w = nav.where(4651.4)
        self.assertEqual((w["last_node"], w["edge"], w["next_node"], w["dir"]),
                         ("N04", "E4", "N05", "fwd"))
        self.assertEqual((nav.relocalized, nav._route_pos, w["along_mm"]), (0, 3, 305.3))
        self.assertIsNone(nav.pop_stop())
        nav.on_patch("green", 4800)
        self.assertEqual(nav.pop_stop()["reason"], "nav_arrived")

    def test_line_gap_keeps_anchor_in_either_direction(self):
        for heading, label, onward in (("f", "fwd", "N08"), ("r", "rev", "N04")):
            nav = Navigator(self.m, start="N05", start_dir=heading)
            nav.set_route(["N05", onward])
            nav.on_patch("green", 0)
            nav.on_gap()
            w = nav.where(8500)
            self.assertEqual((w["last_node"], w["dir"], w["next_node"]), ("N05", label, onward))
            self.assertTrue(w["known"])
            self.assertNotIn("along_mm", w)
            nav.on_patch("green", 9000)
            self.assertEqual(nav.where()["next_node"], onward)
            self.assertIsNone(nav.pop_stop())
            nav.on_patch(self.m.nodes[onward]["color"], 9010)
            self.assertEqual(nav.pop_stop()["node"], onward)

    def test_merge_evidence_is_not_overruled_by_estimated_distance(self):
        nav = Navigator(self.m, start="N01")
        nav.set_route(["N01", "J02", "J03", "N04", "N05"])
        nav.on_patch("orange", 0)
        nav.on_split("left", 10)
        nav.on_merge(20000)
        self.assertEqual(nav.where()["last_node"], "J03")
        self.assertEqual(nav._route_pos, 2)
        self.assertIsNone(nav.pop_stop())

    def test_relocalize_on_unexpected_patch_without_guessing_a_heading(self):
        nav = Navigator(self.m, start="N01")
        nav.on_patch("orange", 0)
        nav.on_patch("skyblue", 100)
        nav.on_patch("skyblue", 120)
        w = nav.where(150)
        self.assertEqual((nav.relocalized, w["last_node"], w["candidates"]), (1, "N08", 2))
        self.assertFalse(w["known"])
        self.assertEqual((w["edge"], w["next_node"], w["dir"]), (None, None, None))
        self.assertNotIn("along_mm", w)
        nav.on_patch("yellow", 200)
        self.assertEqual((nav.where()["dir"], nav.where()["next_node"]), ("fwd", "J06"))

    def test_unexpected_other_patch_still_stops_reserved_route(self):
        nav = Navigator(self.m, start="N04")
        nav.set_route(["N04", "N05"])
        nav.on_patch("purple", 0)
        nav.on_gap()
        nav.on_patch("red", 10)
        self.assertEqual(nav.where()["last_node"], "N03")
        self.assertEqual(nav.pop_stop()["reason"], "nav_off_route")

    def test_duplicate_early_and_normal_reports_cannot_request_a_second_stop(self):
        nav = Navigator(self.m, start="N04", hold_at_end=True)
        nav.set_route(["N04", "N05"])
        nav.on_patch("purple", 0)
        nav.on_patch("green", 300)
        self.assertEqual(nav.pop_stop()["reason"], "nav_hold")
        nav.on_patch_early("green", 330)
        nav.on_patch("green", 330)
        self.assertIsNone(nav.pop_stop())
        self.assertEqual(nav.at_node, "N05")

    def test_no_spur_turn_when_entry_heading_is_unknown(self):
        nav = Navigator(self.m, goal="D04")
        nav.on_patch("purple", 0)
        self.assertEqual(nav.where()["candidates"], 2)
        self.assertIsNone(nav.spur)
        stop = nav.pop_stop()
        self.assertTrue(stop["hold"])
        self.assertIsNone(stop["pos"])
        self.assertNotEqual(stop["reason"], "nav_arrived")

    def test_turn_changes_heading_and_real_revisit_counts(self):
        nav = Navigator(self.m, start="N04")
        nav.set_route(["N04", "N05", "N04"])
        nav.on_patch("purple", 0)
        nav.on_patch("green", 100)
        self.assertEqual(nav.pop_stop()["type"], "uturn")
        nav.uturned(180)
        nav.on_patch("green", 200)
        self.assertIsNone(nav.pop_stop())
        self.assertEqual(nav.where()["dir"], "rev")
        nav.on_patch("purple", 300)
        self.assertEqual(nav.pop_stop()["reason"], "nav_arrived")
        self.assertEqual(nav._route_pos, 2)
