"""Offline N06 guard checks. The synthetic images do not establish travel distance."""
import contextlib
import io
import json
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from agv import hw
from field02 import approach as trial


def image(i):
    """A synthetic straight stripe crossing the yellow region, then bare mat."""
    frame = np.full((240, 320, 3), (222, 232, 240), dtype=np.uint8)
    if i <= 20:
        frame[120:, 105:216] = (35, 195, 235)
    frame[:, 151:170] = (28, 28, 28)
    frame[15:25, 5+i:9+i] = (150, 160, 170)
    return frame


class CameraClock:
    def __init__(self):
        self.now = 0.
        self.frames = 0
        self.delay = {}
        self.closed = False

    def monotonic(self):
        return self.now

    def read(self):
        self.frames += 1
        self.now += self.delay.get(self.frames, .05)
        return image(self.frames)

    def close(self):
        self.closed = True


class FakeDrive:
    def __init__(self):
        self.calls = []

    def set(self, left, right):
        self.calls.append((left, right))

    def stop(self):
        self.calls.append((0., 0.))


class TestApproach(unittest.TestCase):
    def setUp(self):
        self.cfg = trial.robotcfg.resolve(robot='physical-2').cfg
        self.camera = CameraClock()
        self.drive = FakeDrive()
        # Drive the supervisor's expiry path explicitly, without wall-clock races.
        modules = SimpleNamespace(Thread=Mock(), Lock=threading.Lock, Event=threading.Event)
        for change in (patch.object(trial, 'time', self.camera), patch.object(trial, 'threading', modules)):
            change.start()
            self.addCleanup(change.stop)
        self.open_cam = self.replace(hw, 'open_camera', return_value=self.camera)
        self.make = self.replace(hw, 'make_motors', return_value=self.drive)
        self.identity = self.replace(trial.drive_02, 'check_identity')
        self.pose = self.replace(trial.drive_02, 'camera_pose',
                                 return_value=self.cfg['arm']['drive_measured_deg'])

    def replace(self, obj, name, **kwargs):
        change = patch.object(obj, name, **kwargs)
        self.addCleanup(change.stop)
        return change.start()

    def invoke(self, args=(), answer='', tty=True, elapsed=0.):
        def confirm(prompt=''):
            self.camera.now += elapsed
            return answer
        output = io.StringIO()
        output.isatty = lambda: tty
        with patch.object(trial.sys, 'argv', ['approach'] + list(args)), \
                patch.object(trial.sys, 'stdin', SimpleNamespace(isatty=lambda: tty)), \
                contextlib.redirect_stdout(output), patch('builtins.input', side_effect=confirm):
            trial.main()
        return output.getvalue()

    def test_default_and_extra_flags_never_open_drive(self):
        for args in ((), ('--enable-motors', '--yes')):
            self.camera.frames = 0
            self.invoke(args)
            self.assertTrue(self.camera.closed)
        self.make.assert_not_called()
        self.assertEqual([], self.drive.calls)

    def test_bad_identity_before_camera_or_drive(self):
        self.identity.side_effect = ValueError('wrong vehicle')
        with self.assertRaises(ValueError):
            self.invoke(['--enable-motors'], 'N06')
        self.open_cam.assert_not_called()
        self.make.assert_not_called()

    def test_interactive_fresh_exact_consent_required(self):
        for answer, tty, age in (('N06', False, 0), ('D06', True, 0), ('N06', True, 61)):
            self.camera.frames = 0
            with self.subTest(answer=answer, tty=tty, age=age), self.assertRaises(RuntimeError):
                self.invoke(['--enable-motors'], answer, tty, age)
            self.assertTrue(self.camera.closed)
        self.make.assert_not_called()

    def test_repeat_pose_check_before_drive(self):
        pose = self.cfg['arm']['drive_measured_deg']
        self.pose.side_effect = [pose, dict(pose, **{'5': pose['5'] + 10.})]
        with self.assertRaises(RuntimeError):
            self.invoke(['--enable-motors'], 'N06')
        self.make.assert_not_called()

    def test_confirmed_trial_reports_abort_and_closes_camera(self):
        # Eight stationary frames before and after approval, one discard, then drive.
        self.camera.delay[20] = .2
        output = self.invoke(['--enable-motors'], 'N06')
        report = json.loads(output.split('AGV_TRIAL ')[1])
        self.make.assert_called_once()
        self.assertTrue(self.camera.closed)
        self.assertEqual((0., 0.), self.drive.calls[-1])
        self.assertIs(report['stop_commanded'], True)
        self.assertIs(report['motion_detected'], False)
        self.assertIsNone(report['estimated_mm'])
        self.assertNotEqual(report['reason'], 'nav_arrived')

    def test_bad_frame_bounds_before_step(self):
        runner = trial.approach(self.cfg)
        for frame, dt in ((None, .05), (image(1)[:120], .05), (image(2), 0.),
                          (image(3), .15), (image(4), float('nan'))):
            with self.assertRaises(RuntimeError):
                trial.guard(runner, frame, dt)
        self.assertEqual(0., runner.odo)

    def test_no_reverse_pivot_wrong_target_or_excess_distance(self):
        for changes, pair in (({}, (.1, -.2)), ({}, (.5, .2)), ({}, (float('nan'), .3)),
                              ({'state': 'pivot'}, (.1, .1)), ({'lost_s': .01}, (.2, .2)),
                              ({'odo': 351.}, (.2, .2)), ({'odo': 25.}, (.2, .2)),
                              ({'odo': 30., '_stop_req': dict(node='N03', pos=335.,
                                                              reason='nav_arrived')}, (.2, .2))):
            runner = trial.approach(self.cfg)
            runner.last_an = trial.analyze(image(1), self.cfg)
            runner.step = Mock(return_value=pair)
            for key, value in changes.items():
                setattr(runner, key, value)
            with self.subTest(changes=changes, pair=pair), self.assertRaises(RuntimeError):
                trial.guard(runner, image(1), .05)

    def test_virtual_approach_stop_no_automatic_departure(self):
        frames = []
        reason, estimate = trial.run_once(self.camera, self.cfg, self.drive, frames)
        self.assertEqual('nav_arrived', reason)
        self.assertTrue(335 <= estimate <= 350)
        self.assertEqual((0., 0.), self.drive.calls[0])
        self.assertEqual((0., 0.), self.drive.calls[-1])
        self.assertTrue(self.drive.calls[1:-1])
        self.assertTrue(all(0 < min(pair) <= max(pair) <= .45 for pair in self.drive.calls[1:-1]))
        self.assertEqual(len(frames), self.camera.frames)
        # Estimated arrival can coexist with an unchanged yellow boundary.
        self.assertFalse(trial.movement(frames)[0])

    def test_repeated_photo_blocked_before_and_during_approach(self):
        def repeated():
            self.camera.now += .05
            return image(1)
        self.camera.read = repeated
        with self.assertRaisesRegex(RuntimeError, 'repeated'):
            trial.stationary(self.camera, self.cfg)
        self.assertEqual([], self.drive.calls)
        with self.assertRaisesRegex(RuntimeError, 'repeated'):
            trial.run_once(self.camera, self.cfg, self.drive)
        self.assertEqual((0., 0.), self.drive.calls[-1])
        self.assertLessEqual(sum(any(pair) for pair in self.drive.calls), 1)

    def test_far_line_only_is_not_enough(self):
        runner = trial.approach(self.cfg)
        runner.last_an = trial.analyze(image(1), self.cfg)
        rows = runner.last_an.rows
        for i in range(runner.last_an.ctrl_idx, len(rows)):
            rows[i] = (rows[i][0], [])
        runner.step = Mock(return_value=(.2, .2))
        runner.odo = 5.
        with self.assertRaisesRegex(RuntimeError, 'near line'):
            trial.guard(runner, image(1), .05)

    def test_movement_requires_enough_yellow_and_downward_displacement(self):
        def sequence(ends):
            for i, end in enumerate(ends):
                frame = image(30 + i)
                frame[118:end, 76:140] = (35, 195, 235)
                yield (i * .05, frame)
        for ends in ([], [120] * 8, [155, 160, 173, 180],
                     [185, 180, 170, 160, 150], [151, 151, 152, 152, 153]):
            self.assertFalse(trial.movement(sequence(ends))[0])
        self.assertTrue(trial.movement(sequence([150, 151, 161, 170, 179, 188]))[0])

    def test_delayed_camera_abort_and_final_stop(self):
        self.camera.delay[3] = .2
        with self.assertRaises(RuntimeError):
            trial.run_once(self.camera, self.cfg, self.drive)
        self.assertEqual(3, self.camera.frames)
        self.assertTrue(any(any(pair) for pair in self.drive.calls))
        self.assertEqual((0., 0.), self.drive.calls[-1])

    def test_keyboard_interrupt_also_stops(self):
        self.camera.read = Mock(side_effect=[image(1), KeyboardInterrupt()])
        with self.assertRaises(KeyboardInterrupt):
            trial.run_once(self.camera, self.cfg, self.drive)
        self.assertEqual((0., 0.), self.drive.calls[-1])

    def test_watchdog_expires_during_blocked_camera(self):
        limit = trial.Limit(self.drive)
        try:
            limit.send(.2, .2)
            self.camera.now += .16
            limit.observe()
            self.assertTrue(limit.done.is_set())
            self.assertEqual((0., 0.), self.drive.calls[-1])
            with self.assertRaises(RuntimeError):
                limit.send(.2, .2)
        finally:
            limit.close()

    def test_total_deadline_cannot_be_refreshed(self):
        limit = trial.Limit(self.drive)
        try:
            for _ in range(24):
                self.camera.now += .1
                limit.send(.2, .2)
            self.camera.now += .1
            with self.assertRaises(RuntimeError):
                limit.send(.2, .2)
        finally:
            limit.close()
        self.assertEqual((0., 0.), self.drive.calls[-1])

    def test_latest_n06_still_only_checks_image_conditions(self):
        root = Path(__file__).resolve().parents[1] / '.field' / '02'
        headers = sorted(root.glob('ground-*/frame.json'))
        if not headers:
            self.skipTest('no local ruler frame')
        header = json.loads(headers[-1].read_text(encoding='utf8'))
        self.assertEqual('physical-2', header['robot'])
        self.assertIs(False, header['motion'])
        raw = headers[-1].with_name('ground.jpg').read_bytes()
        full = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        frame = cv2.resize(full, (320, 240), interpolation=cv2.INTER_AREA)
        scan = trial.analyze(frame, self.cfg)
        self.assertTrue(.20 <= scan.patch_fracs['yellow'] <= .32)
        row, stripe = scan.rows[scan.ctrl_idx]
        self.assertEqual(header['row'], row)
        self.assertEqual(1, len(stripe))
        self.assertLess(abs(stripe[0] - scan.w / 2.), .25 * scan.w)
        # One photo cannot confirm a live camera, a clear path, or remaining distance.
        self.make.assert_not_called()


if __name__ == '__main__':
    unittest.main()
