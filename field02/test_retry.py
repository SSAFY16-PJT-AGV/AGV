"""No I/O. Short N06 retry with synthetic views, a fake clock and a recording drive."""
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from field02 import approach
from field02.test_approach import CameraClock, FakeDrive, image


def view(number, top=150, side='left'):
    frame = image(30 + number)
    frame[:, 151:170] = (222, 232, 240)
    if top is not None:
        frame[top:, 80:240] = (35, 195, 235)
    if side is None:
        frame[:, 151:170] = (28, 28, 28)
    else:
        # Approximate the observed profile of the longitudinal stripe and
        # diverging branch. A mirrored frame is a right-side spur.
        for path in ([(216, 0), (207, 72), (200, 132), (193, 193), (183, 239)],
                     [(44, 165), (61, 181), (86, 193), (128, 206), (184, 223)]):
            cv2.polylines(frame, [np.array(path, dtype=np.int32)], False, (28, 28, 28), 16)
        if side == 'right':
            frame = cv2.flip(frame, 1)
    return frame


class RetryCamera(CameraClock):
    def __init__(self, source):
        super().__init__()
        self.source = source

    def read(self):
        self.frames += 1
        if self.frames > 64:
            raise AssertionError('retry did not end')
        self.now += self.delay.get(self.frames, .05)
        return self.source(self.frames)


class Trace(FakeDrive):
    def __init__(self, camera):
        super().__init__()
        self.camera = camera
        self.trace = []

    def set(self, left, right):
        self.trace.append((self.camera.frames, self.camera.now, left, right))
        super().set(left, right)

    def stop(self):
        self.trace.append((self.camera.frames, self.camera.now, 0., 0.))
        super().stop()


class TestRetry(unittest.TestCase):
    def setUp(self):
        self.cfg = approach.robotcfg.resolve(robot='physical-2').cfg
        self.camera = RetryCamera(view)
        self.drive = Trace(self.camera)
        self.frames, self.details = [], {}
        threads = SimpleNamespace(Thread=Mock(), Lock=threading.Lock, Event=threading.Event)
        for change in (patch.object(approach, 'time', self.camera),
                       patch.object(approach, 'threading', threads)):
            change.start()
            self.addCleanup(change.stop)

    def once(self):
        return approach.run_once(self.camera, self.cfg, self.drive, self.frames,
                                 retry=True, details=self.details)

    def test_stationary_yellow_with_left_spur(self):
        x = approach.stationary(self.camera, self.cfg, retry=True)
        self.assertAlmostEqual(192.5, x, delta=2.)
        self.assertGreaterEqual(self.camera.frames, 3)
        self.assertEqual([], self.drive.calls)

    def test_stationary_rejects_right_spur_or_missing_yellow(self):
        for side, top in [('right', 150), ('left', None), ('left', 236)]:
            self.camera.source = lambda i: view(i, top, side)
            with self.subTest(side=side, top=top), self.assertRaises(RuntimeError):
                approach.stationary(self.camera, self.cfg, retry=True)
        self.assertEqual([], self.drive.calls)

    def test_no_initial_yellow_no_forward_output(self):
        self.camera.source = lambda i: view(i, None)
        with self.assertRaises(RuntimeError):
            self.once()
        self.assertFalse(any(any(pair) for pair in self.drive.calls))

    def test_stop_on_first_exit_then_confirm_while_stationary(self):
        visible = [150] * 4 + [160, 170, 180, 190, 200, 210, 220, 230, 236]
        self.camera.source = lambda i: view(i, visible[i-1] if i <= len(visible) else None)
        reason, estimated = self.once()
        self.assertEqual('yellow_exit', reason)
        self.assertTrue(0. < estimated <= 160.)
        self.assertTrue(self.details['yellow_motion'])
        self.assertFalse(self.details['branch'])
        self.assertEqual('arrived', self.details['exit_state'])
        self.assertGreaterEqual(self.camera.frames, len(visible) + 5)
        self.assertTrue(any(any(pair) for pair in self.drive.calls))
        self.assertFalse(any(l or r for n, _, l, r in self.drive.trace if n < 3))
        after = [(n, l, r) for n, _, l, r in self.drive.trace if n > len(visible)]
        self.assertEqual(len(visible) + 1, after[0][0])
        self.assertTrue(all((l, r) == (0., 0.) for _, l, r in after))

    def test_wrong_spur_before_first_command(self):
        self.camera.source = lambda i: view(i, side='right')
        with self.assertRaises(RuntimeError):
            self.once()
        self.assertFalse(any(any(pair) for pair in self.drive.calls))

    def test_reappearance_after_stop_does_not_restart_or_confirm(self):
        sequence = [150] * 4 + [160, 170, 180, 190, 200, 210, 220, 230, 236, None, None, 225]
        self.camera.source = lambda i: view(i, sequence[i-1])
        with self.assertRaises(RuntimeError):
            self.once()
        self.assertEqual('blocked', self.details['exit_state'])
        self.assertFalse(any(l or r for n, _, l, r in self.drive.trace if n >= 14))

    def test_abrupt_occlusion_stops_without_arrival(self):
        self.camera.source = lambda i: view(i, 140 if i <= 6 else None, None)
        with self.assertRaises(RuntimeError):
            self.once()
        self.assertLessEqual(self.camera.frames, 7)
        self.assertEqual((0., 0.), self.drive.calls[-1])

    def test_delayed_camera_aborts(self):
        self.camera.delay[5] = .2
        with self.assertRaises(RuntimeError):
            self.once()
        self.assertLessEqual(self.camera.frames, 5)
        self.assertEqual((0., 0.), self.drive.calls[-1])

    def test_no_yellow_exit_cannot_extend_retry(self):
        with self.assertRaisesRegex(RuntimeError, 'short run timeout'):
            self.once()
        self.assertAlmostEqual(1.2, self.camera.now)
        self.assertLess(self.details['nominal_mm'], 160)
        self.assertEqual((0., 0.), self.drive.calls[-1])
        moving = [(t, l, r) for _, t, l, r in self.drive.trace if l or r]
        self.assertTrue(moving)
        self.assertTrue(all(t < 1.2 and 0 < l <= .45 and 0 < r <= .45 for t, l, r in moving))

    def test_distance_limit_even_before_deadline(self):
        self.camera.delay = {i: .04 for i in range(1, 50)}
        self.camera.source = lambda i: view(i, 140, None)
        with self.assertRaisesRegex(RuntimeError, 'short approach limit'):
            self.once()
        self.assertLess(self.camera.now, 1.2)
        self.assertGreaterEqual(self.details['nominal_mm'], 160)
        self.assertEqual((0., 0.), self.drive.calls[-1])


if __name__ == '__main__':
    unittest.main()
