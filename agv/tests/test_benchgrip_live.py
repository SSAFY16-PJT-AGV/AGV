"""Offline only. No ports, sensors, camera pipeline or server."""
import contextlib
import io
import time
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from agv import arm
from agv.perception.scene import Box, finish, render
from agv.tests.test_arc_shelf import Bus
from agv.tools import benchgrip, benchgrip_live as live


class Bench02Tests(unittest.TestCase):
    def setUp(self):
        self.cfg, self.model, _ = benchgrip.bench_config()
        self.layout = live.ShelfLayout(self.cfg)
        self.bus = Bus()
        self.camera = Mock()
        self.view = live.LiveView(self.camera, self.bus, lambda: True,
                                  self.cfg, self.model, 30, 7)
        # Synthetic fixtures only. Never loaded from a robot.
        self.profile = dict(robot='physical-2', measured=True, calibration_sha256='unit-test',
                            slot_id=7, item='milk', camera_pose='test-camera',
                            center_mm=[200, 38, 166], yaw_deg=0,
                            box_center_mm=[220, 0, 166], box_yaw_deg=0,
                            tolerance_mm=3, tolerance_deg=5, lift_q2=374,
                            bounds={k: [300, 800] for k in '12345'},
                            speeds=dict.fromkeys('12345', 75), step_ticks=9,
                            grips={'milk': dict(goal=395, contact=[398, 405])})
        ticks = {str(i): row['position'] for i, row in self.bus.rows.items()}
        self.records = [dict(shelf='N02', slot=3, action=a, ticks=ticks)
                        for a in ('grasp', 'place')]
        self.site = Mock()
        self.site.permitted.return_value = True
        self.site.observe_target.side_effect = self.observe

    def target(self):
        with patch.object(live.robotcfg, 'read_json', return_value=self.profile):
            return live.load_target(self.layout, 7, 30, self.records, 'unit-test')

    def test_no_default_motion_or_invalid_identity(self):
        with patch.object(live.teach_shelf, 'read_bus') as opener, contextlib.redirect_stderr(io.StringIO()):
            for args in ([], ['--id', '30'], ['--execute', '--id', '30'],
                         ['--inspect', '--execute', '--id', '30', '--slot-id', '7']):
                with self.assertRaises(SystemExit):
                    live.main(args)
            for file_id, env_id in ((None, 'physical-2'), ('physical-1', 'physical-2'),
                                    ('physical-2', 'physical-1')):
                with patch.object(live.robotcfg, '_read_id_file', return_value=file_id), \
                        patch.object(live.robotcfg, 'robot_id', return_value=(env_id, 'test')):
                    self.assertEqual(1, live.main(['--inspect', '--id', '30']))
            opener.assert_not_called()

    def test_requires_matching_measurements_and_both_poses(self):
        for bad in [dict(measured=False), dict(robot='physical-1'), dict(slot_id=6),
                    dict(item='egg'), dict(calibration_sha256='changed'),
                    dict(tolerance_mm=float('nan')), dict(box_yaw_deg=None)]:
            with patch.dict(self.profile, bad), self.assertRaises(ValueError):
                self.target()
        self.records.pop()
        with self.assertRaises(ValueError):
            self.target()

    def test_missing_local_profile_or_site_never_opens_bus(self):
        args = ['--execute', '--id', '30', '--slot-id', '7']
        with patch.object(live, 'identity'), \
                patch.object(live.teach_shelf, 'read_bus') as opener, \
                patch.object(live.hw, 'GstCamera') as camera, \
                patch.object(live.teach_shelf, 'history', return_value=self.records), \
                contextlib.redirect_stderr(io.StringIO()):
            with patch.object(live, 'load_target', side_effect=FileNotFoundError()):
                self.assertEqual(1, live.main(args))
            with patch.object(live, 'load_target', return_value=self.target()), \
                    patch.object(live.importlib, 'import_module', side_effect=ImportError()):
                self.assertEqual(1, live.main(args))
            camera.assert_not_called()
            opener.assert_not_called()

    def test_cli_inspection_has_no_actuator_or_site_dependency(self):
        @contextlib.contextmanager
        def bus():
            yield self.bus, lambda: True
        with patch.object(live, 'identity'), patch.object(live.teach_shelf, 'read_bus', bus), \
                patch.object(live.hw, 'GstCamera', return_value=self.camera), \
                patch.object(live.teach_shelf, 'history', return_value=[]), \
                patch.object(live.LiveView, 'inspect', return_value={}), \
                patch.object(live, 'execute_once') as execute, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0, live.main(['--inspect', '--id', '30']))
            self.assertIn('"motion_requested": false', out.getvalue())
            execute.assert_not_called()
            self.camera.close.assert_called_once_with()
            self.assertFalse(self.bus.writes)

    def test_inspection_real_detector_and_in_memory_images(self):
        angles = self.cfg['observe_pose']['servo_angles']
        for key, angle in angles.items():
            pos = round(arm.RAW_CENTER + angle * arm.RAW_PER_DEG)
            self.bus.rows[int(key)].update(position=pos, goal=pos)
        rot, trans = benchgrip.bench_transform(self.cfg['robot_geom'], angles)
        scene = [Box([220, 0, 166], 0, [40, 40, 40], 160, [(30, 0, 0, 25)]),
                 Box([205, 38, 166], 0, [10, 34, 40], 160, [(7, 0, 0, 25)])]
        image = render(self.model, rot, trans, scene, wall_x=500.)
        rng = np.random.RandomState(3)
        self.camera.read.side_effect = [cv2.cvtColor(finish(image, rng), cv2.COLOR_GRAY2BGR)
                                        for _ in range(6)]
        # Use simulated time for the fixture. Stale samples are tested separately.
        with patch.object(live.time, 'monotonic', return_value=1.):
            result = self.view.inspect()
        self.assertEqual('milk', result['box']['type'])
        self.assertEqual(3, result['box']['n'])
        self.assertAlmostEqual(200, result['slot_observations'][0]['center_mm'][0], delta=3)
        self.assertEqual([], self.bus.writes)
        sample = dict(frame=self.view.previous, received_at=1., sequence=4)
        markers = live.aruco.detect(cv2.resize(sample['frame'], (640, 360)))
        fixed = [m for m in markers if m.id == 7]
        product = [m for m in markers if m.id == 30]
        self.assertEqual((1, 1), (len(fixed), len(product)))
        with patch.object(live.time, 'monotonic', return_value=1.), \
                patch.object(live.aruco, 'detect', return_value=fixed) as detect:
            with self.assertRaises(ValueError):
                self.view.measure(sample)
            _, box, anchor = self.view.measure(sample, allow_occlusion=True)
            self.assertIsNone(box)
            self.assertAlmostEqual(200, anchor['center_mm'][0], delta=3)
            for wrong in ([], fixed + product * 2, fixed + [Mock(id=31)]):
                detect.return_value = wrong
                with self.assertRaises(ValueError):
                    self.view.measure(sample, allow_occlusion=True)

    def test_no_repeat_no_stale_no_wrong_camera(self):
        self.camera.read.return_value = np.zeros((720, 1280, 3), np.uint8)
        self.view.latest()
        with self.assertRaises(RuntimeError):
            self.view.latest()
        self.camera.read.return_value = np.zeros((360, 640, 3), np.uint8)
        with self.assertRaises(RuntimeError):
            self.view.latest()
        self.camera.read.return_value = np.ones((720, 1280, 3), np.uint8)
        with patch.object(live.time, 'monotonic', side_effect=[1., 2.]), self.assertRaises(RuntimeError):
            self.view.latest()

    def observe(self, sample, cmd):
        closed = self.bus.rows[4]['position'] <= 405
        raised = self.bus.rows[2]['position'] > 363
        held = closed and (raised or cmd['op'] == 'place')
        return dict(shelf='N02', slot=3, slot_id=7, item='milk', center_mm=[200, 38, 166],
                    yaw_deg=0, camera_pose='test-camera', sequence=sample['sequence'],
                    depth_confirmed=True, path_clear=True, aligned=True, supported=not raised,
                    gripped=closed, carrying='milk' if held else None,
                    state='empty' if held else 'milk')

    def simulate(self, approved=True, bad_anchor=False, hidden=lambda: False):
        profile, command = self.target()
        view = self.view
        def latest():
            view.sequence += 1
            return dict(sequence=view.sequence, received_at=time.monotonic(), frame=view.sequence)
        view.latest = latest
        view.inspect = Mock()
        box = dict(type='milk', center_mm=[220, 0, 166], yaw_deg=0)
        anchor = dict(center_mm=[200, 10 if bad_anchor else 38, 166], yaw_deg=0)
        def measure(sample, allow_occlusion=False):
            if hidden():
                if not allow_occlusion:
                    raise ValueError('marker required')
                return None, None, anchor
            return None, box, anchor
        view.measure = Mock(side_effect=measure)
        with patch.object(live.teach_shelf, 'history', return_value=self.records), \
                patch.object(live, 'identity'), patch.object(live.sys.stdin, 'isatty', return_value=True), \
                patch('builtins.input', return_value='PICK RETURN physical-2 N02 3 milk' if approved else ''):
            live.execute_once(view, profile, command, self.site)

    def test_refuses_without_approval(self):
        with self.assertRaisesRegex(RuntimeError, 'approval'):
            self.simulate(approved=False)
        self.assertFalse(self.bus.writes)

    def test_speed_mismatch_before_approval(self):
        self.bus.rows[2]['speed'] += 1
        with self.assertRaisesRegex(ValueError, 'speed'):
            self.simulate()
        self.assertFalse(self.bus.writes)

    def test_unverified_anchor_or_depth(self):
        with self.assertRaises(ValueError):
            self.simulate(bad_anchor=True)
        self.site.observe_target.side_effect = lambda s, c: dict(self.observe(s, c), depth_confirmed=False)
        with self.assertRaises(RuntimeError):
            self.simulate()
        self.assertFalse(self.bus.writes)

    def test_stop_or_owner_loss(self):
        self.view.exclusive = lambda: False
        with self.assertRaises(RuntimeError):
            self.simulate()
        self.assertFalse(self.bus.writes)
        self.view.exclusive = lambda: True
        self.bus.after_write = lambda: setattr(self.site.permitted, 'return_value', False)
        with self.assertRaisesRegex(RuntimeError, 'arm_state_unknown'):
            self.simulate()
        self.assertEqual(1, len(self.bus.writes))

    def test_real_controller_one_fake_cycle(self):
        self.simulate()
        self.assertEqual(1, self.bus.writes.count((4, 395)))
        self.assertEqual(1, self.bus.writes.count((4, 466)))
        self.assertEqual((2, 374), self.bus.writes[-1])
        self.assertEqual(2, self.view.inspect.call_count)

    def test_occlusion_during_grip_and_transfer_uses_new_evidence(self):
        self.simulate(hidden=lambda: self.bus.rows[4]['position'] <= 405)
        self.assertEqual((2, 374), self.bus.writes[-1])
        samples = [args[0]['sequence'] for args, kwargs in self.site.observe_target.call_args_list]
        self.assertEqual(sorted(set(samples)), samples)
        self.assertGreater(len(samples), len(self.bus.writes))

    def test_no_cached_observation_when_marker_hidden(self):
        def stale(sample, cmd):
            obs = self.observe(sample, cmd)
            if obs['state'] == 'empty':
                obs['sequence'] -= 1
            return obs
        self.site.observe_target.side_effect = stale
        with self.assertRaisesRegex(RuntimeError, 'arm_state_unknown at lift'):
            self.simulate(hidden=lambda: self.bus.rows[4]['position'] <= 405)
        self.assertNotIn((4, 466), self.bus.writes)

    def test_final_release_requires_reacquired_marker(self):
        with self.assertRaisesRegex(RuntimeError, 'arm_state_unknown at verify_release'):
            self.simulate(hidden=lambda: (4, 466) in self.bus.writes and self.bus.rows[2]['position'] == 374)
        self.assertEqual(1, self.bus.writes.count((4, 395)))

    def test_no_occlusion_without_contact_or_verified_support(self):
        held = dict(item='milk', carrying='milk', state='empty', gripped=True)
        resting = dict(item='milk', carrying=None, state='milk', gripped=False, supported=True)
        for stage in ('verify_empty', 'approach', 'close', 'lift', 'verify_release'):
            self.assertFalse(live.confirms_occlusion(stage, 'milk', resting))
        for stage in ('verify_lift', 'verify_held', 'lower', 'verify_support', 'release'):
            self.assertTrue(live.confirms_occlusion(stage, 'milk', held))
            self.assertFalse(live.confirms_occlusion(stage, 'milk', dict(held, gripped=False)))
            self.assertFalse(live.confirms_occlusion(stage, 'milk', dict(held, carrying='egg')))
        for stage in ('release', 'retreat'):
            self.assertTrue(live.confirms_occlusion(stage, 'milk', resting))
            self.assertFalse(live.confirms_occlusion(stage, 'milk', dict(resting, supported=False)))
