"""N06 post-patch checks. Only synthetic frames, a fake clock and a recording drive."""
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from field02 import approach
from field02.test_retry import RetryCamera, Trace


def stripe(i, left=176, fault=None):
    """A single 20 px dark stripe centered on x=185.5 by default."""
    frame = np.full((240, 320, 3), (222, 232, 240), dtype=np.uint8)
    frame[10, 10] = (i, 0, 0)  # fresh synthetic exposure outside the line ROI
    if fault == 'color':
        frame[150:, 40:120] = (35, 195, 235)
    if fault == 'branch':
        frame[:, 95:114] = (28, 28, 28)
    if fault != 'lost':
        frame[:, left:left+20] = (28, 28, 28)
    return frame


class TestEdge(unittest.TestCase):
    def setUp(self):
        self.cfg = approach.robotcfg.resolve(robot='physical-2').cfg
        self.cam = RetryCamera(stripe)
        self.drive = Trace(self.cam)
        self.frames, self.result = [], {}
        # Dispatch the watchdog explicitly in its own test, without a real thread.
        threads = SimpleNamespace(Thread=Mock(), Lock=threading.Lock, Event=threading.Event)
        for change in (patch.object(approach, 'time', self.cam),
                       patch.object(approach, 'threading', threads)):
            change.start()
            self.addCleanup(change.stop)

    def advance(self, **kwargs):
        return approach.advance_from_edge(self.cam, self.cfg, self.drive,
                                          self.frames, self.result, **kwargs)

    def test_eight_stable_fresh_frames(self):
        self.assertAlmostEqual(approach.stationary_edge(self.cam, self.cfg), 185.5, delta=.5)
        self.assertEqual(self.cam.frames, 8)
        self.assertEqual(self.drive.trace, [])

    def test_recover_single_bright_row_from_actual_contrast_only(self):
        for colour, works in [((111, 102, 124), True), ((222,232,240), False)]:
            image = stripe(0)
            image[:,176:196] = (65,57,75)  # observed tape outside the reflective band
            image[153:162, 176:196] = colour
            a = approach.analyze(image,self.cfg)
            self.assertFalse(a.rows[a.ctrl_idx-3][1])
            b = approach.offset_analysis(image,a,self.cfg)
            if works:
                self.assertAlmostEqual(approach.clear_mainline(b),185.5,delta=1.)
            else:
                with self.assertRaises(RuntimeError):
                    approach.clear_mainline(b)

    def test_no_recovery_of_broad_gap_or_second_stripe(self):
        for extra in ('gap','fork'):
            image = stripe(0)
            image[:,176:196] = (65,57,75)
            image[153:162, 176:196] = (111,102,124)
            if extra == 'gap':
                image[165:174,176:196] = (222,232,240)
            else:
                image[165:174,110:126] = (10,10,10)
            a = approach.analyze(image,self.cfg)
            with self.assertRaises(RuntimeError):
                approach.clear_mainline(approach.offset_analysis(image,a,self.cfg))

    def test_standstill_rejects_new_position_jitter_missing_line_branch_or_color(self):
        sources = {
            'changed': lambda i: stripe(i, 150),
            'unstable': lambda i: stripe(i, 176 if i % 2 else 184),
            'missing': lambda i: stripe(i, fault='lost'),
            'fork': lambda i: stripe(i, fault='branch'),
            'yellow': lambda i: stripe(i, fault='color'),
            'frozen': lambda i: stripe(1),
        }
        for name, source in sources.items():
            self.cam.source = source
            with self.subTest(name=name), self.assertRaises(RuntimeError):
                approach.stationary_edge(self.cam, self.cfg)
        self.assertEqual(self.drive.trace, [])

    def test_standstill_rejects_delayed_exposure(self):
        self.cam.delay[3] = .16
        with self.assertRaisesRegex(RuntimeError, 'camera not ready'):
            approach.stationary_edge(self.cam, self.cfg)
        self.assertEqual(self.drive.trace, [])

    def check_forward(self, goal=75., deadline=.60):
        self.assertEqual(self.drive.calls[0], (0., 0.))
        self.assertEqual(self.drive.calls[-1], (0., 0.))
        moving = self.drive.trace[1:-1]
        self.assertTrue(moving)
        for _, t, left, right in moving:
            self.assertLess(t, deadline)
            self.assertTrue(.10 <= right < left <= .40)  # right-of-center stripe
            self.assertLess(left - right, .20)
        self.assertLessEqual(self.drive.trace[-1][1], deadline + 1e-9)
        self.assertEqual(self.result['offset_goal_mm'], goal)
        self.assertLessEqual(self.result['offset_elapsed'], deadline)

    def test_bounded_forward_segment(self):
        reason, estimate = self.advance()
        self.check_forward()
        self.assertEqual(reason, 'offset_limit')
        self.assertTrue(74. <= estimate <= 75.)
        self.assertEqual(len(self.frames), self.cam.frames)

    def test_slow_camera_hits_time_limit_before_distance(self):
        self.cam.delay = {i: .1 for i in range(1, 10)}
        reason, estimate = self.advance()
        self.check_forward()
        self.assertEqual(reason, 'offset_timeout')
        self.assertLess(estimate, 74.)

    def test_center_from_front_tip_is_one_bounded_segment(self):
        # Wheel commands are the only distance input, not a measured arrival.
        reason, estimate = self.advance(center=True)
        self.check_forward(goal=110., deadline=.90)
        self.assertEqual(reason, 'offset_limit')
        self.assertTrue(109. <= estimate <= 110.)
        self.assertGreater(self.drive.trace[-2][1], .60)
        self.assertEqual(self.cam.frames, len(self.frames))

    def test_center_absolute_deadline_before_nominal_distance(self):
        # All gaps are legal. The first exposure costs .13 s before any command.
        self.cam.delay = {i: .11 for i in range(2, 10)}
        self.cam.delay[1] = .13
        reason, estimate = self.advance(center=True)
        self.check_forward(goal=110., deadline=.90)
        self.assertEqual(reason, 'offset_timeout')
        self.assertAlmostEqual(self.result['offset_elapsed'], .90)
        self.assertLess(estimate, 109.)

    def test_center_late_faults_stop_without_an_extra_command(self):
        # Faults occur after the earlier 75 mm mode would already have stopped.
        for fault in ('delay', 'duplicate', 'branch', 'color', 'lost', 'steering'):
            with self.subTest(fault=fault):
                def source(i):
                    if i < 14:
                        return stripe(i)
                    if fault == 'duplicate':
                        return stripe(i - 1)
                    if fault == 'steering':
                        return stripe(i, left=188)
                    return stripe(i, fault=fault)
                self.cam.source = source
                self.cam.frames, self.cam.now = 0, 0.
                self.cam.delay = {14: .151} if fault == 'delay' else {}
                self.drive = Trace(self.cam)
                self.frames, self.result = [], {}
                with self.assertRaises(RuntimeError):
                    self.advance(center=True)
                self.assertEqual(self.cam.frames, 14)
                self.assertEqual(self.drive.trace[-2][0], 13)
                self.assertEqual(self.drive.trace[-1][2:], (0., 0.))
                self.check_forward(goal=110., deadline=.90)

    def test_center_watchdog_stops_after_a_late_camera_gap(self):
        limit = approach.Limit(self.drive, .90)
        for tick in range(8):
            self.cam.now = tick / 10.
            limit.send(.30, .25)
        self.cam.now += .151
        with patch.object(limit.done, 'wait', side_effect=[False, True]):
            limit.observe()
        self.assertTrue(limit.done.is_set())
        self.assertLess(self.cam.now, .90)
        self.assertEqual(self.drive.calls[-1], (0., 0.))
        with self.assertRaises(RuntimeError):
            limit.send(.30, .25)

    def test_first_frame_with_branch_never_sends_power(self):
        self.cam.source = lambda i: stripe(i, fault='branch')
        with self.assertRaises(RuntimeError):
            self.advance()
        self.assertTrue(self.drive.calls)
        self.assertFalse(any(any(pair) for pair in self.drive.calls))

    def test_first_frame_must_match_just_checked_reference(self):
        self.cam.source = lambda i: stripe(i, 184)
        reference = approach.stationary_edge(self.cam, self.cfg)
        self.cam.source = stripe
        with self.assertRaisesRegex(RuntimeError, 'line changed before motion'):
            approach.advance_from_edge(self.cam, self.cfg, self.drive,
                                       self.frames, self.result, reference=reference)
        self.assertEqual(len(self.frames), 1)
        self.assertTrue(self.drive.calls)
        self.assertFalse(any(any(pair) for pair in self.drive.calls))

    def test_mid_segment_fault_stops_without_retry(self):
        cases = {
            'camera gap': lambda i: stripe(i),
            'repeated image': lambda i: stripe(i-1),
            'branch': lambda i: stripe(i, fault='branch'),
            'yellow': lambda i: stripe(i, fault='color'),
            'lost': lambda i: stripe(i, fault='lost'),
            'shift': lambda i: stripe(i, 150),
            'invalid': lambda i: None,
        }
        for name, failure in cases.items():
            with self.subTest(name=name):
                self.cam.frames = 0
                self.cam.now = 0.
                self.cam.delay = {4: .16} if name == 'camera gap' else {}
                self.cam.source = lambda i: stripe(i) if i < 4 else failure(i)
                self.drive = Trace(self.cam)
                self.frames, self.result = [], {}
                with self.assertRaises(RuntimeError):
                    self.advance()
                self.assertEqual(self.cam.frames, 4)
                self.assertTrue(any(any(pair) for pair in self.drive.calls))
                self.assertEqual(self.drive.calls[-1], (0., 0.))
                self.assertFalse(any(l or r for n, _, l, r in self.drive.trace if n >= 4))

    def test_watchdog_stops_during_a_blocked_read_and_latches(self):
        limit = approach.Limit(self.drive, .60)
        limit.send(.30, .25)
        self.cam.now = .151
        with patch.object(limit.done, 'wait', side_effect=[False, True]):
            limit.observe()
        self.assertTrue(limit.done.is_set())
        self.assertEqual(self.drive.calls[-1], (0., 0.))
        with self.assertRaises(RuntimeError):
            limit.send(.30, .25)
        self.assertEqual(self.drive.calls, [(.30, .25), (0., 0.)])

    def test_watchdog_absolute_deadline_survives_frequent_updates(self):
        limit = approach.Limit(self.drive, .60)
        for tick in range(6):
            self.cam.now = tick / 10.
            limit.send(.30, .25)
        self.cam.now = .60
        with patch.object(limit.done, 'wait', side_effect=[False, True]):
            limit.observe()
        self.assertTrue(limit.done.is_set())
        self.assertEqual(self.drive.trace[-1][1:], (.60, 0., 0.))
        with self.assertRaises(RuntimeError):
            limit.send(.30, .25)


if __name__ == '__main__':
    unittest.main()
