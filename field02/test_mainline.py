"""Offline N06 to N03 supervisor tests. No camera, motor, timer thread or network."""
from copy import deepcopy
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from agv.runner import ExploreRunner
from field02 import approach, mainline
from field02.test_approach import CameraClock, image
from field02.test_retry import Trace


def stripe(i):
    return image(i + 30)


class RouteCamera(CameraClock):
    def __init__(self):
        super().__init__()
        self.source = stripe

    def read(self):
        self.frames += 1
        if self.frames > 150:
            raise AssertionError('no route deadline')
        self.now += self.delay.get(self.frames, .05)
        return self.source(self.frames)


class TestMainline(unittest.TestCase):
    def setUp(self):
        self.cfg = approach.robotcfg.resolve(robot='physical-2').cfg
        self.cam = RouteCamera()
        threads = SimpleNamespace(Thread=Mock(), Lock=threading.Lock, Event=threading.Event)
        for change in (patch.object(approach, 'time', self.cam),
                       patch.object(mainline, 'time', self.cam),
                       patch.object(approach, 'threading', threads)):
            change.start()
            self.addCleanup(change.stop)

    def blocked(self, error=RuntimeError):
        self.cam.now = 0.
        self.cam.frames = 0
        self.drive = Trace(self.cam)
        self.frames, self.details = [], {}
        with self.assertRaises(error):
            mainline.run_route(self.cam, self.cfg, self.drive, self.frames, self.details)
        self.assertGreaterEqual(len(self.drive.calls), 2)
        self.assertEqual(self.drive.calls[0], (0., 0.))
        self.assertEqual(self.drive.calls[-1], (0., 0.))
        self.moves = [(i, t) for i, t, l, r in self.drive.trace if l or r]
        for i, t, l, r in self.drive.trace:
            if l or r:
                self.assertTrue(0 < l <= .45 and 0 < r <= .45 and abs(l-r) <= .30)
                self.assertLess(t, 6.5)

    def test_forward_route_is_isolated(self):
        before = deepcopy(self.cfg)
        r = mainline.make_runner(self.cfg)
        self.assertIsInstance(r, ExploreRunner)
        self.assertEqual(r.ex.route, ['N06', 'J06', 'J07', 'N03'])
        self.assertEqual((r.ex.target, r.ex.final), ('N03', 'N03'))
        where = r.ex.where()
        self.assertEqual((where['edge'], where['next_node'], where['dir'],
                          where['candidates']), ('E7', 'J06', 'fwd', 1))
        self.assertEqual(r.ex.m.edges['E7']['from'], 'N06')
        self.assertIsNone(r.ex.spur)
        self.assertIsNot(r.ex.route, mainline.ROUTE_03)
        self.assertEqual(self.cfg, before)

    def test_wrong_yellow_patch_blocks_before_forward(self):
        self.cam.source = lambda i: image(1)
        self.blocked()
        self.assertEqual(self.cam.frames, 1)
        self.assertFalse(self.moves)

    def test_wrong_camera_blocks_before_forward(self):
        for frame in (None, stripe(1)[::2, ::2], stripe(1)[:, :, 0],
                      stripe(1).astype(np.float32)):
            with self.subTest(shape=getattr(frame, 'shape', None)):
                self.cam.source = lambda i: frame
                self.blocked()
                self.assertEqual(self.cam.frames, 1)
                self.assertFalse(self.moves)

    def test_frozen_image_copy_cannot_sustain_motion(self):
        self.cam.source = lambda i: stripe(1)
        self.blocked()
        self.assertEqual(self.cam.frames, 2)
        self.assertEqual(self.moves, [(1, .05)])

    def test_line_loss_immediately_stops(self):
        self.cam.source = lambda i: stripe(i) if i < 4 else np.full_like(stripe(i), 200)
        self.blocked()
        self.assertEqual(self.cam.frames, 4)
        self.assertEqual([i for i, _ in self.moves], [1, 2, 3])

    def test_manual_interrupt_after_departure(self):
        def interrupted(i):
            if i == 4:
                raise KeyboardInterrupt()
            return stripe(i)
        self.cam.source = interrupted
        self.blocked(KeyboardInterrupt)
        self.assertEqual([i for i, _ in self.moves], [1, 2, 3])

    def test_zero_or_expired_frame_interval(self):
        for gap in (.0, .15, .18):
            with self.subTest(gap=gap):
                self.cam.delay[1] = gap
                self.blocked()
                self.assertFalse(self.moves)
                self.assertEqual(self.cam.frames, 1)
        self.cam.delay = {3: .16}
        self.blocked()
        self.assertEqual([i for i, _ in self.moves], [1, 2])

    def inject(self, change):
        runner = mainline.make_runner(self.cfg)
        step = runner.step

        def altered(frame, dt):
            pair = step(frame, dt)
            return change(runner, pair) if self.cam.frames == 2 else pair

        with patch.object(runner, 'step', altered), \
                patch.object(mainline, 'make_runner', return_value=runner):
            self.blocked()
        self.assertEqual(self.cam.frames, 2)
        self.assertEqual(self.moves, [(1, .05)])

    def test_bad_motor_pair_never_reaches_drive(self):
        for pair in ((-.01, .2), (.21, 0.), (.451, .3), (.2, float('nan')),
                     (.4, .09)):
            with self.subTest(pair=pair):
                self.inject(lambda r, original: pair)

    def test_route_or_direction_change_stops(self):
        for field, value in [('dir', 'rev'), ('edge', 'E6'), ('edge', None)]:
            def divert(runner, pair):
                where = runner.ex.where()
                where[field] = value
                runner.ex.where = Mock(return_value=where)
                return pair
            with self.subTest(field=field, value=value):
                self.inject(divert)

    def test_wrong_itinerary_or_split_stops(self):
        def skipped(runner, pair):
            runner.ex.route = ['N06', 'J07', 'N03']
            return pair

        def reversed_junctions(runner, pair):
            runner.ex.route = ['N06', 'J07', 'J06', 'N03']
            return pair

        def right_turn(runner, pair):
            runner.choice = 'right'
            return pair

        for change in (skipped, reversed_junctions, right_turn):
            with self.subTest(change=change.__name__):
                self.inject(change)

    def test_distance_and_time_limits(self):
        for field, value in [('odo', 900.), ('t', 6.5)]:
            def expire(runner, pair):
                setattr(runner, field, value)
                return pair
            with self.subTest(field=field):
                self.inject(expire)

    def test_straight_line_without_destination_never_reports_arrival(self):
        self.blocked()
        self.assertTrue(self.moves)
        self.assertLessEqual(self.cam.now, 6.55)
        self.assertLessEqual(self.details['nominal_mm'], 900.)
        self.assertFalse(self.details['red_exit'])


if __name__ == '__main__':
    unittest.main()
