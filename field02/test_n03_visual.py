"""N06→J06→J07→N03 with the physical-2 visual stop policy in memory.

    python -B -m unittest field02.test_n03_visual -v

Only the policy gets the physical ID. Mat and Trial supply all pixels, time,
and kinematics. There is no motor, camera adapter, broker, or field recording.
The camera example constrains one projected row, not the real floor footprint.
"""
from copy import copy
import math
import unittest
from unittest.mock import patch

import numpy as np

from agv import robotcfg
from agv.linecam import analyze
from agv.patch_exit import PatchExit
from agv.runner import ExploreRunner
from field02 import test_n03_plan as plan


class IndexedMat:
    """Represent distinct synthetic exposures even during a stationary hold."""
    def __init__(self, mat):
        self.source, self.d = mat, mat.d
        self.count = 0

    def camera_view(self, pose, camera):
        frame = self.source.camera_view(pose, camera)
        self.count += 1
        frame[10, 10] = (self.count % 256, self.count // 256, 0)
        return frame


def physical_trial(mat, camera, cfg):
    # Keep the same simulated camera, dynamics and clock as test_n03_plan.
    def physical_runner(*args, **kwargs):
        kwargs['robot_id'] = 'physical-2'
        return ExploreRunner(*args, **kwargs)

    with patch.object(plan, 'ExploreRunner', physical_runner):
        return plan.Trial(IndexedMat(mat), camera, cfg, 'J06')


def red_rows(scan, cfg, side=slice(None)):
    """Measure red y10, y50 and y90 in a full view or either half of it."""
    hue, sat, val = scan.patch_roi
    pc = cfg['patch']
    red = np.zeros(hue.shape, dtype=bool)
    for lo, hi in pc['colors']['red']:
        red |= (lo <= hue) & (hue <= hi)
    red &= (sat >= pc['s_min']) & (val >= pc['v_min'])
    counts = red[:, side].sum(axis=1)
    counts[counts < 8] = 0
    if not counts.any():
        raise AssertionError('No reliable red row')
    bins = np.searchsorted(counts.cumsum(), counts.sum() * np.array([.1, .5, .9]))
    return tuple((bins + scan.h - hue.shape[0]).tolist())


class TestN03Visual(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = robotcfg.resolve(robot='physical-2').cfg
        cls.graph = plan.NavMap.load(plan.MAP)
        cls.camera = plan.camera_example(193, cls.cfg['geom']['ctrl_ahead_mm'], 2.)
        cls.mat = plan.Mat(plan.MAT)
        for patch_ in cls.mat.d['patches']:
            if patch_['node'] in ('N06', 'N03'):
                patch_['size'] = [cls.cfg['patch']['length_mm']] * 2
        cls.mat.image = cls.mat.render()
        cls.start = next(p['center'] for p in cls.mat.d['patches'] if p['node'] == 'N06')
        # A paired optical control: omit ONLY the D03 ink when rendering.
        # Map, route, other stripes, profile, patch geometry and camera stay fixed.
        cls.no_tee = copy(cls.mat)
        cls.no_tee.curves = [curve for path, curve in zip(cls.mat.d['paths'], cls.mat.curves)
                             if not (path.get('spur') and path.get('node') == 'N03')]
        cls.no_tee.image = cls.no_tee.render()

    def test_d03_ink_shifts_the_red_median_on_the_left(self):
        self.assertEqual(len(self.mat.curves) - len(self.no_tee.curves), 1)

        def shift(mat, side=slice(None)):
            points = []
            for mm in (515., 520.):
                pose = (self.start[0] - mm, self.start[1], math.pi)
                scan = analyze(mat.camera_view(pose, self.camera), self.cfg)
                self.assertGreater(scan.patch_fracs['red'], self.cfg['patch']['on_frac'])
                points.append(red_rows(scan, self.cfg, side))
            return tuple(b - a for a, b in zip(*points))

        top, middle, bottom = shift(self.mat)
        self.assertLess(middle, -6)
        self.assertLessEqual(max(abs(top), abs(bottom)), 2)
        self.assertLess(shift(self.mat, slice(None, 160))[1], -20)
        self.assertLessEqual(abs(shift(self.mat, slice(160, None))[1]), 2)
        self.assertLessEqual(abs(shift(self.no_tee)[1]), 2)

    def tee_frame(self, index, mm, mirror=False):
        pose = (self.start[0] - mm, self.start[1], math.pi)
        frame = self.mat.camera_view(pose, self.camera)
        frame[10, 10] = (index, 0, 0)
        return frame[:, ::-1].copy() if mirror else frame

    def ready(self, direction, mirror=False):
        detector = PatchExit.for_node(self.cfg, self.graph, 'N03', direction=direction)
        states = [detector.update(self.tee_frame(i, 515., mirror)) for i in range(3)]
        self.assertEqual(states, ['observe', 'observe', 'tracking'])
        return detector

    def test_only_confirmed_forward_left_tee_can_use_right_half(self):
        for heading, mirror in ((None, False), ('r', False), ('f', True)):
            with self.subTest(heading=heading, mirror=mirror):
                detector = self.ready(heading, mirror)
                self.assertEqual(detector.update(self.tee_frame(3, 520., mirror)), 'blocked')
        with patch.object(self.graph, 'spur_side_at', return_value='right'):
            detector = self.ready('f')
            self.assertEqual(detector.update(self.tee_frame(3, 520.)), 'blocked')

    def test_tee_is_not_motion_and_cannot_confirm_disappearance(self):
        detector = self.ready('f')
        self.assertEqual(detector.update(self.tee_frame(3, 520.)), 'tracking')
        self.assertFalse(detector.movement_detected)
        self.assertFalse(detector.shrinking)
        self.assertEqual(detector.update(self.tee_frame(4, 640.)), 'blocked')
        self.assertEqual(detector.reason, 'target lost before bottom exit')

    def test_second_abrupt_shift_cannot_be_explained_by_the_same_tee(self):
        detector = self.ready('f')
        self.assertEqual(detector.update(self.tee_frame(3, 520.)), 'tracking')
        self.assertEqual(detector.update(self.tee_frame(4, 525.)), 'blocked')
        self.assertEqual(detector.reason, 'abrupt target displacement or occlusion')

    def test_occlusion_or_missing_center_during_tee_is_blocked(self):
        for cause in ('occluded', 'center', 'far shoulder'):
            with self.subTest(cause=cause):
                detector = self.ready('f')
                frame = self.tee_frame(3, 520.)
                if cause == 'occluded':
                    frame[150:, 40:245] = (222, 232, 240)
                elif cause == 'center':
                    frame[147:155, 158:163] = (222, 232, 240)
                else:
                    frame[198:216, 180:190] = (222, 232, 240)
                self.assertEqual(detector.update(frame), 'blocked')
                self.assertEqual(detector.update(self.tee_frame(4, 520.)), 'blocked')

    def test_unknown_direction_blocks_before_confirmed_exit(self):
        trial = physical_trial(self.mat, self.camera, self.cfg)
        runner = trial.runner
        self.assertTrue(runner._visual_stops)
        self.assertEqual(self.cfg['patch']['exit_offset_mm'], 75.)
        create = PatchExit.for_node

        def without_direction(cfg, graph, node, direction=None):
            return create(cfg, graph, node)

        with patch.object(PatchExit, 'for_node', side_effect=without_direction):
            trial.until_stop()
        self.assertEqual([e['choice'] for e in trial.events('split')], ['left'])
        self.assertEqual(trial.events('stop_planned')[-1]['node'], 'N03')
        self.assertEqual(trial.outputs[-1], plan.ZERO)
        self.assertEqual((runner.state, runner.hold_reason), ('hold', 'nav_off_route'))
        self.assertTrue(runner._exit_fault)
        blocked, = trial.events('patch_exit_blocked')
        self.assertEqual(blocked['reason'], 'abrupt target displacement or occlusion')
        self.assertAlmostEqual(runner.odo, 523.6, delta=6.)
        self.assertGreater(trial.error('N03'), 270.)
        self.assertFalse(trial.events('patch_exit'))
        self.assertFalse(trial.nav.holds_for('N03'))
        self.assertFalse(runner.resume())

    def check_visual_stop(self, trial):
        self.assertTrue(trial.runner._visual_stops)
        self.assertEqual(trial.runner.finish_reason, 'nav_arrived')
        self.assertEqual(trial.outputs[-1], plan.ZERO)
        self.assertFalse(trial.events('patch_exit_blocked'))
        event, = trial.events('patch_exit')
        self.assertEqual((event['node'], event['color']), ('N03', 'red'))
        self.assertAlmostEqual(trial.runner.odo - event['odo_mm'], 75., delta=1.)
        # In this projection, exit + 75 mm still leaves the axle outside
        # the square. A navigation label is not proof of a physical arrival.
        self.assertGreater(trial.pose[0] - trial.centers['N03'][0],
                           self.cfg['patch']['length_mm'] / 2.)

    def test_mapped_forward_route_preserves_stationary_exit_confirmation(self):
        trial = physical_trial(self.mat, self.camera, self.cfg)
        trial.until_stop()
        self.check_visual_stop(trial)
        self.assertEqual([e['choice'] for e in trial.events('split')], ['left'])
        self.assertEqual([e['color'] for e in trial.events('patch')], ['red'])
        self.assertEqual(trial.nav.where()['last_node'], 'N03')
        self.assertEqual(trial.nav.relocalized, 0)
        self.assertLessEqual(set(trial.states), {'follow'})
        last_stop = max(i for i, pair in enumerate(trial.outputs[:-1]) if pair == plan.ZERO)
        self.assertEqual(trial.outputs[last_stop-4:last_stop+1], [plan.ZERO] * 5)
        self.assertTrue(all(0. < v <= .40 for pair in trial.outputs[last_stop+1:-1] for v in pair))

    def test_optical_control_exposes_difference_between_exit_and_arrival(self):
        trial = physical_trial(self.no_tee, self.camera, self.cfg)
        trial.until_stop()
        self.check_visual_stop(trial)


if __name__ == '__main__':
    unittest.main()
