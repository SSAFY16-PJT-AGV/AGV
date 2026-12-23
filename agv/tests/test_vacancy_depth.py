"""Ray distances come from the current synthetic capture, never from shelf truth."""
from contextlib import redirect_stdout
import io
import math
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np

from agv.perception import scene
from agv.perception.camera import CameraModel, camera_to_body
from agv.perception.shelf import ShelfLayout, load_config


def small_camera():
    return CameraModel('pinhole', [[50, 0, 12], [0, 50, 11], [0, 0, 1]], [0.] * 4, (25, 23))


class RangeImageTests(unittest.TestCase):
    def test_nearest_surface_along_unit_ray_in_mm_including_no_hit(self):
        origin = np.array([10., 0., 50.])
        rotation, _ = camera_to_body(load_config()['robot_geom'], {})
        rays = np.array([[[0., 0.], [1., 0.], [0., .75]]])
        cube = scene.Box([70., 0., 50.], 0., [40.] * 3, 150.)
        img, distances = scene.render(None, rotation, origin, [cube], wall_x=110., rays=rays,
                                      with_ranges=True)
        self.assertEqual(img.shape, distances.shape)
        np.testing.assert_allclose(distances, [[40., 100. * math.sqrt(2.), 50. / .6]])
        _, open_air = scene.render(None, rotation, origin, [], rays=rays, with_ranges=True)
        self.assertTrue(np.isposinf(open_air[0, 0]))

    def test_unmarked_cube_same_gray_as_empty_background_changes_range_only(self):
        rotation, _ = camera_to_body(load_config()['robot_geom'], {})
        rays = np.zeros((1, 1, 2))
        def capture(boxes):
            return scene.render(None, rotation, [10., 0., 50.], boxes, wall_x=110., rays=rays,
                                with_ranges=True)
        cube = scene.Box([70., 0., 50.], 0., [40.] * 3, 150.)
        marked = scene.Box([70., 0., 50.], 0., [40.] * 3, 150., [(30, 0., 0., 25.)])
        empty, far = capture([])
        occupied, close = capture([cube])
        np.testing.assert_array_equal(empty, occupied)
        np.testing.assert_array_equal(close, capture([marked])[1])
        self.assertEqual((far.item(), close.item()), (100., 40.))

    def test_render_case_adds_aligned_ranges_without_changing_color_or_truth(self):
        cfg = load_config()
        cfg['shelf']['shelf_ids'] = {'N02': [5]}
        layout = ShelfLayout(cfg)
        args = (cfg, small_camera(), layout, (170., 0., 0.), {1: {'marker_id': 30}},
                {'5': -math.degrees(math.atan2(55., 95.))})
        old, truth = scene.render_case(*args, rng=np.random.RandomState(0))
        image, actual, distances = scene.render_case(*args, rng=np.random.RandomState(0), with_ranges=True)
        np.testing.assert_array_equal(old, image)
        self.assertEqual(truth, actual)
        self.assertEqual(image.shape, distances.shape)
        self.assertAlmostEqual(distances[11, 12], math.hypot(95., 55.))

    def test_shelfsim_forwards_each_range_image_to_perception(self):
        from agv.tools import shelfsim
        captures = []
        def record(image, *args, **kwargs):
            captures.append((image, kwargs.get('ranges_mm')))
            return {'shelf': {'ok': False}, 'slots': []}
        with patch.object(shelfsim, 'camera_from_config', return_value=small_camera()), \
                patch.object(shelfsim, 'perceive_shelf', side_effect=record), redirect_stdout(io.StringIO()):
            shelfsim.main(['--n', '2', '--seed', '1'])
        self.assertEqual(len(captures), 2)
        for image, distances in captures:
            self.assertIsNotNone(distances)
            self.assertEqual(image.shape, distances.shape)
        self.assertIsNot(captures[0][1], captures[1][1])


@unittest.skipUnless((Path(__file__).resolve().parents[2] / 'sim/mat/task_demo.py').is_file(),
                     'warehouse simulator unavailable')
class PairedTaskCaptureTests(unittest.TestCase):
    def make_sim(self):
        from sim.mat import task_demo
        state = {'pose': (0., 0., 0.), 't': 0.}
        def record(image, *args, **kwargs):
            return kwargs.get('ranges_mm')
        with patch.object(task_demo, 'camera_from_config', return_value=small_camera()), \
                patch('agv.perception.shelf.perceive_shelf', side_effect=record):
            world, _, tasks = task_demo.make_task_sim(state)
        return world, tasks

    def test_legacy_warehouse_capture_still_returns_only_the_image(self):
        world, _ = self.make_sim()
        pose = (0., 0., 0.)
        self.assertIsInstance(world.render(pose, {}), np.ndarray)
        image, distances = world.render(pose, {}, with_ranges=True)
        self.assertEqual(image.shape, distances.shape)

    def test_wrong_replaced_missing_and_replayed_captures_never_supply_old_ranges(self):
        world, tasks = self.make_sim()
        image = np.zeros((2, 3), np.uint8)
        newer = image.copy()
        ranges = np.full(image.shape, 490.)
        stream = [(image, ranges), (newer, ranges), (image, ranges), (newer, ranges),
                  (image, ranges), (None, None)]
        with patch.object(world, 'render', side_effect=stream):
            original = tasks.grab()
            self.assertIs(tasks._perceive(original), ranges)
            self.assertIsNone(tasks._perceive(original))
            captured = tasks.grab()
            self.assertIsNone(tasks._perceive(captured.copy()))
            self.assertIsNone(tasks._perceive(captured))
            replaced = tasks.grab()
            tasks.grab()
            self.assertIsNone(tasks._perceive(replaced))
            stale = tasks.grab()
            self.assertIsNone(tasks.grab())
            self.assertIsNone(tasks._perceive(stale))
