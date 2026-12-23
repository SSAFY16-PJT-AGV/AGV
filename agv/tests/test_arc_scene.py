"""Geometry checks on synthetic boxes only. No camera capture or servos."""
import math
from pathlib import Path
import unittest

import numpy as np

from agv.perception import scene
from agv.perception.camera import CameraModel
from agv.perception.shelf import ShelfLayout, load_config


class ShelfCountTests(unittest.TestCase):
    def test_single_slot_shelf_is_centred_and_has_no_phantom_slots(self):
        cfg = load_config()
        cfg["shelf"]["shelf_ids"] = {"single": [11], "wide": [1, 2, 3, 4, 5]}
        layout = ShelfLayout(cfg)
        _, truth = scene.build_shelf_scene(cfg, layout, (170, 6, 0),
                                           {1: {"marker_id": 30}}, shelf_id="single")
        self.assertEqual(list(truth["slots"]), [1])
        self.assertAlmostEqual(truth["slots"][1]["center_mm"][1], 6.)

    def test_random_contents_respect_the_selected_shelf_count(self):
        cfg = load_config()
        cfg["shelf"]["shelf_ids"] = {"single": [11], "wide": [1, 2, 3, 4, 5]}
        _, contents = scene.random_case(np.random.RandomState(5), cfg, ShelfLayout(cfg), p_empty=0.)
        self.assertEqual(sorted(contents), [1])
        _, contents = scene.random_case(np.random.RandomState(5), cfg, ShelfLayout(cfg),
                                         p_empty=0., shelf_id="wide")
        self.assertEqual(sorted(contents), [1, 2, 3, 4, 5])


class ArcSceneTests(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()
        self.layout = ShelfLayout(self.cfg, map_ref="mat_ssafy_v3@v0")

    def test_outer_faces_and_box_centers_follow_the_print_drawing(self):
        boxes, truth = scene.build_shelf_scene(self.cfg, self.layout, (145., 0., 0.),
                                               {1: {"marker_id": 30}, 4: {"marker_id": 32}},
                                               shelf_id="N02")
        # With the pan axis at (0,0), the outside faces are 145 mm from it.
        # The box centers are 180 mm out and 20 mm above the deck.
        for slot, mid, sign in ((1, 5, 1), (4, 8, -1)):
            obj = truth["slots"][slot]
            np.testing.assert_allclose(obj["center_mm"], (127.279, sign * 127.279, 120.), atol=.001)
            self.assertAlmostEqual(obj["yaw_deg"], sign * 45.)
            panel, = [b for b in boxes if any(m[0] == mid for m in b.marks)]
            front = panel.c - panel.R[:, 0] * panel.h[0]
            np.testing.assert_allclose(front[:2], (102.530, sign * 102.530), atol=.001)
            self.assertAlmostEqual(panel.h[1] * 2, 46.)
            self.assertAlmostEqual(front[2] + panel.marks[0][2], 82.)

    def test_setback_sideways_offset_and_yaw_are_local_to_each_face(self):
        _, truth = scene.build_shelf_scene(self.cfg, self.layout, (190., 10., -45.),
                                           {1: dict(marker_id=30, setback=7., dy=3., yaw=4.)})
        slot = truth["slots"][1]
        np.testing.assert_allclose(slot["center_mm"], (259.470, 115.530, 120.), atol=.001)
        self.assertAlmostEqual(slot["yaw_deg"], 4.)

    def test_nominal_shelf_front_is_relative_to_pan_axis(self):
        self.cfg["robot_geom"]["s1_axis_x_mm"] = 39.
        pose, _ = scene.random_case(np.random.RandomState(9), self.cfg, self.layout,
                                    stop_xy_mm=0., stop_yaw_deg=0., shelf_id="N02")
        self.assertEqual(pose, (184., 0., 0.))


@unittest.skipUnless((Path(__file__).resolve().parents[2] / "sim/mat/warehouse.py").is_file(),
                     "warehouse simulator unavailable")
class ArcWarehouseTests(unittest.TestCase):
    def setUp(self):
        from sim.mat.warehouse import VirtualWarehouse
        cfg = load_config()
        layout = ShelfLayout(cfg, map_ref="mat_ssafy_v3@v0")
        cam = CameraModel("pinhole", np.eye(3), [0.] * 4, (4, 3))
        mat = {"paths": [{"node": "N02", "spur": True, "points": [(0., -100.), (0., 20.)]}]}
        self.world = VirtualWarehouse(mat, cfg, layout, cam)
        self.pose = (0., 0., math.pi / 2.)

    def test_outer_slot_placement_round_trips_in_parked_coordinates(self):
        # 30 mm forward pan offset. An outer box center is behind the
        # virtual middle of the front, but ahead of its own panel.
        for slot, y in ((1, 127.279), (4, -127.279)):
            cmd = {"center_mm": [157.279, y, 120.]}
            self.world.place(self.pose, cmd, "milk")
            self.assertEqual(self.world.snapshot()["N02"], {slot: "milk"})
            self.assertEqual(self.world.pick(self.pose, cmd, tol_mm=.01), (True, None, "milk"))

    def test_placement_in_the_gap_between_the_two_middle_slots_is_lost(self):
        self.world.place(self.pose, {"center_mm": [210., 0., 120.]}, "milk")
        self.assertEqual(self.world.snapshot()["N02"], {})

    def test_stock_with_no_setback_uses_target_radius(self):
        self.world.put("N02", 2, "milk", dy=0., yaw=0.)
        cmd = {"center_mm": [203.867, 46.587, 120.]}
        self.assertEqual(self.world.pick(self.pose, cmd, tol_mm=.01), (True, None, "milk"))
