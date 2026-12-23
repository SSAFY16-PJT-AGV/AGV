"""Offline J06 continuation. All images, elapsed time and drive outputs are synthetic."""
from copy import deepcopy
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from field02 import approach, mainline, resume03
from field02.test_retry import RetryCamera, Trace


ZERO = (0., 0.)


def view(i, top=68, bottom=90, x=165, width=84):
    frame = np.full((240, 320, 3), (222, 232, 240), np.uint8)
    frame[top:bottom, 160-width//2:160+width//2] = (40, 40, 200)
    frame[:, x-9:x+10] = (28, 28, 28)
    frame[10, 10] = (i, 100, 100)  # distinct exposures, including when stopped
    return frame


def sequence(i):
    # Red advances down to the team's patch ROI, pauses during acquisition,
    # then leaves through the bottom, with a centred stripe still visible.
    entry = [(68, 90), (72, 108), (80, 125), (92, 144), (102, 164),
             (112, 182), (124, 200), (132, 220), (140, 240)]
    if i <= len(entry):
        return view(i, *entry[i-1], width=84 if i == 1 else 120)
    tops = [140]*5 + [154, 168, 180, 192, 205, 216, 225, 231]
    j = i - len(entry) - 1
    return view(i, tops[j] if j < len(tops) else 240, 240, x=160, width=120)


class TestResume03(unittest.TestCase):
    def setUp(self):
        self.cfg = approach.robotcfg.resolve(robot='physical-2').cfg
        self.cam = RetryCamera(view)
        threads = SimpleNamespace(Thread=Mock(), Lock=threading.Lock, Event=threading.Event)
        for change in (patch.object(approach, 'threading', threads),
                       patch.object(approach, 'time', self.cam),
                       patch.object(resume03, 'time', self.cam)):
            change.start()
            self.addCleanup(change.stop)

    def reset_camera(self, source, delay=None):
        self.cam.source = source
        self.cam.now, self.cam.frames = 0., 0
        self.cam.delay = delay or {}

    def test_restore_unique_incoming_edge_preserves_configuration(self):
        before = deepcopy(self.cfg)
        r = resume03.restore_03(self.cfg)
        self.assertEqual(r.ex.route, ['N06', 'J06', 'J07', 'N03'])
        self.assertEqual(r.ex.where(), dict(known=True, last_node='J06', next_node='J07',
                                           edge='E8', candidates=1, dir='fwd'))
        self.assertEqual((r.ex.target, r.ex.final), ('N03', 'N03'))
        self.assertFalse(r.ex.spur)
        self.assertIsNone(r._stop_req)
        self.assertEqual(self.cfg, before)

    def test_changed_map_or_ambiguous_split_cannot_be_restored(self):
        graph = mainline.NavMap.load(mainline.drive_02.MAP)
        graph.nodes['J06']['branches']['left'] = 'E13'
        with patch.object(mainline.NavMap, 'load', return_value=graph):
            with self.assertRaisesRegex(RuntimeError, 'wrong mainline map'):
                resume03.restore_03(self.cfg)
        for change in (dict(candidates=2), dict(edge='E13'), dict(known=False)):
            r = mainline.make_runner(self.cfg)
            pos = dict(known=True, edge='E8', next_node='J07', candidates=1)
            pos.update(change)
            with self.subTest(change=change), patch.object(resume03, 'make_runner', return_value=r), \
                    patch.object(r.ex, 'where', return_value=pos):
                with self.assertRaisesRegex(RuntimeError, 'ambiguous J06 continuation'):
                    resume03.restore_03(self.cfg)

    def test_stationary_requires_eight_independent_aligned_views(self):
        self.assertAlmostEqual(resume03.check_03(self.cam, self.cfg), 165., delta=1.)
        self.assertEqual(self.cam.frames, 8)
        for source in (lambda i: view(1), lambda i: view(i)[::2], lambda i: view(i, 0, 0),
                       lambda i: view(i, 90, 115), lambda i: view(i, x=200),
                       lambda i: view(i, x=165 if i < 8 else 173),
                       lambda i: view(i, 68, 90 if i < 8 else 98)):
            self.reset_camera(source)
            with self.assertRaises(RuntimeError):
                resume03.check_03(self.cam, self.cfg)
        self.reset_camera(view, {8: .16})
        with self.assertRaisesRegex(RuntimeError, 'invalid stationary view'):
            resume03.check_03(self.cam, self.cfg)

    def run_sequence(self, source=sequence, delay=None):
        self.reset_camera(source, delay)
        self.drive, self.frames, self.details = Trace(self.cam), [], {}
        try:
            return resume03.continue_03(self.cam, self.cfg, self.drive, self.frames, self.details)
        finally:
            self.assertEqual(self.drive.calls[0], ZERO)
            self.assertEqual(self.drive.calls[-1], ZERO)
            self.moves = [i for i, _, left, right in self.drive.trace if left or right]
            for left, right in self.drive.calls:
                if (left, right) != ZERO:
                    self.assertTrue(.10 <= left <= .42 and .10 <= right <= .42)
                    self.assertLess(abs(left - right), .20)

    def test_red_exit_requires_five_stopped_frames_before_offset(self):
        reason, _ = self.run_sequence()
        self.assertEqual(reason, 'red_exit_offset_stop')
        self.assertEqual(self.details['restored_edge'], 'E8')
        self.assertEqual(self.details['last_node'], 'N03')
        self.assertTrue(self.details['red_exit'] and self.details['red_motion'])
        self.assertGreaterEqual(len(self.details['red_progress']), 5)
        self.assertEqual(self.details['route_events'], ['patch'])
        self.assertEqual(self.drive.calls[23:28], [ZERO]*5)
        self.assertIn(28, self.moves)

    def test_next_blue_ends_offset_immediately(self):
        def next_patch(i):
            frame = sequence(i)
            if i == 29:
                frame[135:175, 92:150] = (200, 40, 40)
            return frame

        reason, _ = self.run_sequence(next_patch)
        self.assertEqual(reason, 'red_exit_next_blue_stop')
        self.assertTrue(self.details['red_exit'])
        self.assertEqual((self.cam.frames, self.moves[-1]), (29, 28))

    def test_lost_destination_request_aborts_even_with_red_visible(self):
        r = resume03.restore_03(self.cfg)
        step = r.step

        def lost(frame, dt):
            pair = step(frame, dt)
            if self.cam.frames == 12:
                self.assertEqual(r._stop_req['node'], 'N03')
                r._stop_req = None
            return pair

        with patch.object(r, 'step', lost), patch.object(resume03, 'restore_03', return_value=r):
            with self.assertRaisesRegex(RuntimeError, 'lost N03 stop request'):
                self.run_sequence()
        self.assertFalse(self.details['red_exit'])
        self.assertEqual(self.moves[-1], 11)

    def test_no_progress_jump_occlusion_reappearance_or_frozen_view_aborts(self):
        for source, reason in ((view, 'no forward visual progress'),
                               (lambda i: view(i, 96, 142) if i == 2 else sequence(i), 'jumped'),
                               (lambda i: view(i, 0, 0) if i == 12 else sequence(i), 'lost before'),
                               (lambda i: sequence(22) if i == 25 else sequence(i), 'reappeared'),
                               (lambda i: sequence(23) if i == 24 else sequence(i), 'frozen')):
            with self.subTest(reason=reason), self.assertRaisesRegex(RuntimeError, reason):
                self.run_sequence(source)
            self.assertFalse(self.details['red_exit'])
            self.assertNotIn(self.cam.frames, self.moves)
        with self.assertRaisesRegex(RuntimeError, 'camera gap'):
            self.run_sequence(delay={2: .16})
        self.assertEqual(self.moves, [1])

    def test_route_turn_and_destination_changes_brake_before_next_output(self):
        cases = [('where', {'edge': 'E13'}), ('where', {'dir': 'rev'}),
                 ('where', {'known': False}), ('where', {'candidates': 2}),
                 ('route', ['J07', 'N03']), ('relocalized', 1), ('spur', {'side': 'left'}),
                 ('choice', 'left'), ('search_side', 'right'), ('odo', 600.),
                 ('_stop_req', {'node': 'D03', 'reason': 'nav_arrived', 'pos': 300.}),
                 ('pair', (.43, .35)), ('pair', (.1, .38)), ('pair', (-.1, .2))]
        for field, value in cases:
            r = resume03.restore_03(self.cfg)
            step = r.step

            def altered(frame, dt):
                pair = step(frame, dt)
                if self.cam.frames == 2:
                    if field == 'where':
                        r.ex.where = Mock(return_value=dict(r.ex.where(), **value))
                    elif field == 'pair':
                        return value
                    else:
                        setattr(r.ex if field in ('route', 'relocalized', 'spur') else r, field, value)
                return pair

            with self.subTest(field=field, value=value), patch.object(r, 'step', altered), \
                    patch.object(resume03, 'restore_03', return_value=r):
                with self.assertRaises(RuntimeError):
                    self.run_sequence()
                self.assertEqual(self.moves, [1])
                self.assertEqual(self.cam.frames, 2)
                self.assertFalse(self.details['red_exit'])


if __name__ == '__main__':
    unittest.main()
