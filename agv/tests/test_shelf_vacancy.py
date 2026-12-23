"""A visible shelf front alone cannot establish that an item was removed."""
import json
import io
from pathlib import Path
import tempfile
from contextlib import redirect_stdout, redirect_stderr
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from agv.perception import aruco, scene, shelf
from agv.task.decide import decide, merge_views, verify, view_from_perception
from agv.task.model import Task

MAP = str(Path(__file__).resolve().parents[2] / 'maps' / 'mat_ssafy_v3.json')


class VacancyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = shelf.load_config()
        cls.cfg['camera_model'].update(size=[640, 360], fx=300., fy=300., cx=320., cy=180.)
        cls.cam = shelf.camera_from_config(cls.cfg)
        cls.cases = {}
        for arc in (False, True):
            layout = shelf.ShelfLayout(cls.cfg, map_ref='mat_ssafy_v3@v0' if arc else None)
            angles = {'1': 30, '5': 8} if arc else cls.cfg['observe_pose']['servo_angles']
            pose = (175. if arc else 170., 0., 0.)
            for full in (False, True):
                contents = {1: {'marker_id': 30}} if full else {}
                img, _ = scene.render_case(cls.cfg, cls.cam, layout, pose, contents, angles,
                                           np.random.RandomState(1), shelf_id='N02')
                cls.cases[arc, full] = (layout, angles, img, aruco.detect(img))

    def observe(self, arc=False, full=True, ids=None, **kwargs):
        layout, angles, image, markers = self.cases[arc, full]
        selected = [m for m in markers if ids is None or m.id in ids]
        return shelf.perceive_shelf(image, self.cfg, self.cam, angles, layout, expect_shelf='N02',
                                    markers=selected, **kwargs)

    def test_product_marker_dropout_cannot_clear_slot_or_complete_pick(self):
        for arc in (False, True):
            with self.subTest(arc=arc):
                layout = self.cases[arc, True][0]
                self.assertEqual(self.observe(arc)['slots'][0]['state'], 'milk')
                missed = self.observe(arc, ids={5, 6, 7, 8})
                self.assertIn(1, missed['shelf']['slot_markers'])
                self.assertEqual(missed['slots'][0]['state'], 'unknown')
                view = merge_views([view_from_perception(missed, 'N02', layout) for _ in range(3)])
                self.assertEqual(decide(Task('unload', 'N02', 1, 'egg'), view, 'egg', 4),
                                 ('fail', 'slot_unknown'))
                self.assertEqual(verify(Task('load', 'N02', 1, 'milk'), view, 'milk'), 'verify_failed')

    def test_uninstrumented_empty_shelf_is_unknown(self):
        for arc in (False, True):
            self.assertTrue(self.observe(arc, False)['shelf']['ok'])
            self.assertEqual({s['state'] for s in self.observe(arc, False)['slots']}, {'unknown'})

    def test_photo_check_does_not_count_missing_captures_as_confirmations(self):
        from agv.tools import shelfcheck
        from unittest.mock import Mock
        layout, angles, image, _ = self.cases[False, False]
        camera = Mock()
        camera.read.side_effect = [None] * 3 + [image, None, None]
        confirmed = self.observe(False, False, ranges_mm=np.full(image.shape, 500.))
        self.assertEqual('empty', confirmed['slots'][0]['state'])
        with patch.object(shelfcheck, 'perceive_shelf', return_value=confirmed):
            merged, _ = shelfcheck.look(camera, 3, self.cfg, self.cam, angles, layout,
                                        'N02', None, 'photo', say=lambda msg: None)
        self.assertEqual('unknown', merged.state_of(1))

    def test_file_replay_cannot_reuse_one_photo_to_confirm_a_vacancy(self):
        from agv.tools import shelfcheck
        layout, angles, image, _ = self.cases[False, False]
        confirmed = self.observe(False, False, ranges_mm=np.full(image.shape, 500.))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'single.png'
            cv2.imencode('.png', image)[1].tofile(str(path))
            camera = shelfcheck.ImageCamera(str(path))
            with patch.object(shelfcheck, 'perceive_shelf', return_value=confirmed):
                merged, rows = shelfcheck.look(camera, 3, self.cfg, self.cam, angles, layout,
                                               'N02', None, 'replay', say=lambda msg: None)
        self.assertEqual(len(rows), 1)
        self.assertEqual(merged.state_of(1), 'unknown')

    def test_reference_needs_exact_robot_map_slot_clear_view_and_texture(self):
        from agv.tools import empty_reference
        layout, angles, img, markers = self.cases[True, False]
        # The simulator's background is flat. Give just the visible background
        # above the shelf independent texture, leaving the front markers intact.
        texture = img.copy()
        y, x = np.indices(img.shape)
        wall = (abs(img.astype(float) - 150) < 12) & (y < min(m.corners[:, 1].min() for m in markers))
        texture[wall] = (150 + 40 * np.sin(x[wall] * .65) + 35 * np.cos(y[wall] * .67)).astype('uint8')
        config = dict(self.cfg, robot_id='unit-1')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'empty.png'
            args = ['--robot', 'unit-1', '--map', MAP, '--image', str(path),
                    '--shelf', 'N02', '--slot', '1', '--pan', '30', '--tilt', '8', '--confirmed-empty']
            def generate(image):
                cv2.imencode('.png', image)[1].tofile(str(path))
                output = io.StringIO()
                with redirect_stdout(output), redirect_stderr(io.StringIO()), \
                        patch.object(empty_reference, 'load_config', return_value=config):
                    code = empty_reference.main(args)
                return code, output.getvalue()
            self.assertNotEqual(0, generate(img)[0])
            self.assertNotEqual(0, generate(self.cases[True, True][2])[0])
            status, result = generate(texture)
            self.assertEqual(0, status)
            refs = json.loads(result)['empty_references']
        def state(image, robot='unit-1', reference=refs, ranges=None):
            cfg = dict(config, robot_id=robot, empty_references=reference)
            return shelf.perceive_shelf(image, cfg, self.cam, angles, layout, markers=markers,
                                        expect_shelf='N02', ranges_mm=ranges)['slots'][0]['state']
        self.assertEqual(state(texture), 'empty')
        self.assertEqual(state(img), 'unknown')
        self.assertEqual(state(self.cases[True, True][2]), 'unknown')
        self.assertEqual(state(texture, robot='other'), 'unknown')
        self.assertEqual(state(texture, ranges=np.zeros(img.shape)), 'unknown')
        self.assertEqual(state(texture, reference={}), 'unknown')
        for change in (dict(map_id='other'), dict(slot_id=6), dict(slot=True), dict(shelf='N01'),
                       dict(samples=[0] * 256), dict(samples=None), dict(corners=[[0, 0]] * 4)):
            ref = {'N02': {'1': dict(refs['N02']['1'], **change)}}
            self.assertEqual(state(texture, reference=ref), 'unknown')

    def test_range_image_must_cover_the_slot_and_see_past_it(self):
        for arc in (False, True):
            layout, angles, image, markers = self.cases[arc, False]
            enough = np.full(image.shape, 500., dtype=float)
            def state(ranges, ids=None):
                return self.observe(arc, False, ids=ids, ranges_mm=ranges)['slots'][0]['state']
            self.assertEqual(state(enough), 'empty')
            self.assertEqual(state(enough, {6, 7, 8}), 'unknown')
            for invalid in (enough[:, 1:], enough[..., None], 'far', np.zeros_like(enough),
                            np.full_like(enough, np.nan), np.full_like(enough, np.inf),
                            np.full_like(enough, 75.), np.ones_like(enough, dtype=bool)):
                self.assertEqual(state(invalid), 'unknown')
            self.assertEqual(self.observe(arc, ranges_mm=enough)['slots'][0]['state'], 'milk')

    def test_same_ray_capture_blocks_empty_when_only_label_is_missing(self):
        for arc in (False, True):
            for full in (False, True):
                layout, angles, image, markers = self.cases[arc, full]
                contents = {1: {'marker_id': 30}} if full else {}
                img, _, distances = scene.render_case(
                    self.cfg, self.cam, layout, (175. if arc else 170., 0., 0.), contents, angles,
                    np.random.RandomState(1), shelf_id='N02', with_ranges=True)
                for_pixels = [m for m in aruco.detect(img) if m.id != 30]
                result = shelf.perceive_shelf(img, self.cfg, self.cam, angles, layout, expect_shelf='N02',
                                               markers=for_pixels, ranges_mm=distances)
                self.assertEqual(result['slots'][0]['state'], 'unknown' if full else 'empty')

    def test_ambiguous_and_unlocatable_detections_veto_empty(self):
        layout, angles, img, markers = self.cases[False, True]
        box, = [m for m in markers if m.id == 30]
        anchor, = [m for m in markers if m.id == 5]
        def result(candidates):
            return shelf.perceive_shelf(img, self.cfg, self.cam, angles, layout, expect_shelf='N02',
                                        markers=candidates, ranges_mm=np.full(img.shape, 500.))['slots'][0]
        self.assertEqual(result(markers + [box])['state'], 'unknown')
        self.assertTrue(result(markers + [box])['ambiguous'])
        fronts = [m for m in markers if m.id != 30]
        self.assertEqual(result(fronts + [anchor])['state'], 'unknown')
        untyped = aruco.Marker(45, box.corners, 0)
        self.assertEqual(result(fronts + [untyped])['state'], 'unknown')
        real = aruco.estimate_pose
        with patch.object(aruco, 'estimate_pose',
                          side_effect=lambda m, *a: [] if m.id == 30 else real(m, *a)):
            self.assertEqual(result(markers)['state'], 'unknown')
