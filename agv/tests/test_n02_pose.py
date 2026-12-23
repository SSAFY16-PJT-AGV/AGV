"""Physical-1 pose wrapper, with fake /proc, wheel registers, camera and SDK."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from agv.tools import n02_pose as pose


class FieldTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.site = self.root / 'AGV-shelf-teaching-physical-1'
        self.trial = self.root / 'AGV-preflight-physical-1/shelfrun75-test/trial'
        self.proc = self.root / 'proc'
        self.proc.mkdir()
        self.source = self.site / 'agv/config/robots/physical-1/arc_shelf.json'
        self.source.parent.mkdir(parents=True)
        self.module = self.trial / 'agv/arm.py'
        self.module.parent.mkdir(parents=True)
        self.module.touch()
        self.teach()
        stack.enter_context(patch.object(pose, 'ROOT', self.root))
        stack.enter_context(patch.object(pose, 'PROC', self.proc))
        stack.enter_context(patch.object(pose.arm, '__file__', str(self.module)))
        self.clock = stack.enter_context(patch.object(pose, 'monotonic', return_value=100.))
        self.wheel = Mock()
        self.wheel.read_byte_data.side_effect = lambda addr, reg: 16 if (reg - 6) % 4 == 3 else 0
        self.open = stack.enter_context(patch.object(pose.motordrv, 'open_bus', return_value=self.wheel))
        self.bus = (Mock(), Mock(return_value=True))
        self.port = stack.enter_context(patch.object(pose.teach_shelf, 'read_bus'))
        self.port.return_value.__enter__.return_value = self.bus
        self.read = stack.enter_context(patch.object(pose.teach_shelf, 'read_positions'))
        self.camera = stack.enter_context(patch.object(pose, '_camera'))
        self.fresh = self.camera.return_value.__enter__.return_value
        self.fresh.return_value = True
        self.move = Mock(return_value={})
        stack.enter_context(patch.dict(sys.modules, {
            'agv.task.arm_trajectory': SimpleNamespace(move_arm=self.move)}))

    def teach(self, robot='physical-1', last=499):
        records = []
        for elbow in (499, last):
            ticks = dict(zip('12345', [484, 356, elbow, 466, 760]))
            records.append(dict(shelf='N02', slot=2, action='grasp', ticks=ticks,
                                captured_at_utc='example', torque=dict.fromkeys(ticks, 1),
                                degrees={k: pose.arm.raw_to_deg(v) for k, v in ticks.items()},
                                span_ticks=dict.fromkeys(ticks, 0)))
        self.source.write_text(json.dumps(dict(format='arc_shelf.v1', robot=robot,
                                               records=records)), encoding='utf8')

    def test_default_reads_only(self):
        self.assertIs(pose.run(), self.read.return_value)
        self.read.assert_called_once_with(*self.bus)
        self.camera.assert_not_called()
        self.move.assert_not_called()
        self.wheel.close.assert_called_once_with()
        self.port.return_value.__exit__.assert_called_once()

    def test_window_checks_wheels_and_stop_between_scans(self):
        def stop_on_second(*args):
            if read.call_count == 2:
                (self.trial / 'STOP').touch()
            return {}
        with patch('agv.task.servo_snapshot.read_snapshot', side_effect=stop_on_second) as read:
            with self.assertRaisesRegex(RuntimeError, 'stop'):
                pose._start_samples()
        self.assertEqual(read.call_count, 2)
        self.wheel.write_byte_data.assert_not_called()
        self.camera.assert_not_called()
        self.move.assert_not_called()
        self.wheel.close.assert_called_once_with()
        self.port.return_value.__exit__.assert_called_once()

    def test_only_arm_target_and_live_permit(self):
        def act(bus, target, permitted, *, record):
            self.assertIs(bus, self.bus)
            self.assertEqual(target, (484, 356, 499))
            self.assertIs(permitted(), True)
            record(dict(action='sample', axis=3, drive=70, position=412))
            return 'verified'
        self.move.side_effect = act
        self.assertEqual(pose.run(True, expires_at=155), 'verified')
        self.open.assert_called_once_with(1)
        addresses = {call[0] for call in self.wheel.read_byte_data.call_args_list}
        self.assertEqual(addresses, {(96, 6 + ch*4 + k)
                                     for ch in (0, 1, 2, 3, 8, 9, 10, 11, 12, 13)
                                     for k in range(4)})
        self.wheel.write_byte_data.assert_not_called()
        self.wheel.close.assert_called_once_with()
        self.camera.return_value.__exit__.assert_called_once()

    def test_invalid_or_old_activation_rejected(self):
        for execute, end in ((1, 160), ('yes', 160), (True, None), (True, 100),
                             (True, 221), (True, float('nan')), (True, float('inf'))):
            with self.subTest(end=end), self.assertRaises((RuntimeError, ValueError)):
                pose.run(execute, expires_at=end)
        self.open.assert_not_called()
        self.move.assert_not_called()

    def test_wrong_robot_or_changed_record(self):
        for robot, last in [('physical-2', 499), ('physical-1', 501)]:
            self.teach(robot, last)
            with self.assertRaises((ValueError, RuntimeError)):
                pose.run(True, expires_at=160)
        self.teach()
        with patch.object(pose.arm, '__file__', str(self.root/'trial/agv/arm.py')):
            with self.assertRaises((ValueError, RuntimeError)):
                pose.run(True, expires_at=160)
        self.move.assert_not_called()

    def test_stop_file_at_any_scope_and_active_wheel(self):
        for folder in (self.root, self.site, self.trial):
            stop = folder / 'STOP'
            stop.touch()
            with self.assertRaises(RuntimeError):
                pose.run(True, expires_at=160)
            stop.unlink()
        self.wheel.read_byte_data.side_effect = lambda addr, reg: int(reg == 58)
        with self.assertRaises(RuntimeError):
            pose.run(True, expires_at=160)
        self.move.assert_not_called()
        self.wheel.close.assert_called_once_with()

    def test_receiver_or_device_owners(self):
        process = self.proc / str(os.getpid()+1)
        (process / 'fd').mkdir(parents=True)
        cmdline = process / 'cmdline'
        cmdline.write_bytes(b'python3\x00-m\x00agv.explore\x00--mode\x00serve\x00')
        with self.assertRaises(RuntimeError):
            pose.run(True, expires_at=160)
        cmdline.write_bytes(b'python3\x00-m\x00unrelated\x00')
        (process / 'fd/7').touch()
        for path in ('/dev/video0', '/dev/ttyTHS1', '/dev/i2c-1'):
            with patch.object(pose.os, 'readlink', return_value=path):
                with self.assertRaises(RuntimeError):
                    pose.run(True, expires_at=160)
        self.move.assert_not_called()

    def test_stale_frame_or_expired_during_warmup(self):
        self.fresh.return_value = False
        with self.assertRaises(RuntimeError):
            pose.run(True, expires_at=160)
        self.fresh.return_value = True
        def expired():
            self.clock.return_value = 160
            return self.fresh
        self.camera.return_value.__enter__.side_effect = expired
        with self.assertRaises(RuntimeError):
            pose.run(True, expires_at=160)
        self.move.assert_not_called()

    def test_midway_invalidation_prevents_further_moves(self):
        def act(bus, target, permitted, *, record):
            self.assertTrue(permitted())
            self.fresh.return_value = False
            self.assertFalse(permitted())
            raise RuntimeError('inactive')
        self.move.side_effect = act
        with self.assertRaisesRegex(RuntimeError, 'inactive'):
            pose.run(True, expires_at=160)
        self.assertEqual(self.move.call_count, 1)
        self.wheel.close.assert_called_once_with()
        self.port.return_value.__exit__.assert_called_once()
        self.camera.return_value.__exit__.assert_called_once()

    def test_stop_or_expiry_during_wheel_check_is_seen_before_write(self):
        def act(bus, target, permitted, *, record):
            self.assertTrue(permitted())
            def stop_during_read(addr, reg):
                if reg == 61:
                    (self.trial/'STOP').touch()
                return 0
            self.wheel.read_byte_data.side_effect = stop_during_read
            self.assertFalse(permitted())
            raise RuntimeError('cancelled')
        self.move.side_effect = act
        with self.assertRaisesRegex(RuntimeError, 'cancelled'):
            pose.run(True, expires_at=160)
        self.assertEqual(self.move.call_count, 1)


class CameraTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        cv2 = Mock()
        self.cam = cv2.VideoCapture.return_value
        self.cam.isOpened.return_value = self.cam.grab.return_value = True
        self.gray = cv2.cvtColor.return_value
        self.gray.mean.return_value = 120
        self.gray.std.return_value = 23
        stack.enter_context(patch.dict(sys.modules, {'cv2': cv2}))
        self.users = stack.enter_context(patch.object(pose, '_check_users'))
        self.clock = stack.enter_context(patch.object(pose, 'monotonic', return_value=1.))

    def test_lost_camera_during_warmup_releases_device(self):
        self.cam.grab.return_value = False
        with self.assertRaisesRegex(RuntimeError, 'warmup'):
            with pose._camera():
                self.fail('exposed a dead camera')
        self.cam.release.assert_called_once_with()

    def test_identical_frames_do_not_grant_live_permit(self):
        self.cam.read.side_effect = [(True, 'a'), (True, 'a'), (False, None)]
        self.gray.tobytes.return_value = b'same'
        with self.assertRaisesRegex(RuntimeError, 'missing'):
            with pose._camera():
                self.fail('exposed a frozen view')
        self.cam.release.assert_called_once_with()

    def test_frame_freshness_expires_while_read_is_blocked(self):
        gate = threading.Event()
        frames = iter(('a', 'b'))
        def read():
            value = next(frames, None)
            if value is None:
                gate.wait(2.)
            return value is not None, value
        self.cam.read.side_effect = read
        self.gray.tobytes.side_effect = [b'a', b'b']
        with pose._camera() as fresh:
            try:
                self.assertTrue(fresh())
                self.clock.return_value = 1.31
                self.assertFalse(fresh())
            finally:
                gate.set()
        self.cam.release.assert_called_once_with()

    def test_competing_receiver_during_warmup_blocks_permit(self):
        self.users.side_effect = RuntimeError('receiver')
        with self.assertRaisesRegex(RuntimeError, 'receiver'):
            with pose._camera():
                self.fail('receiver running')
        self.cam.read.assert_not_called()
        self.cam.release.assert_called_once_with()
