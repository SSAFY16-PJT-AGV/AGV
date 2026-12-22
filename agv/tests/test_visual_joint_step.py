import threading
import unittest
from unittest.mock import patch

from agv.task.visual_joint_step import execute_joint_step


class Clock:
    def __init__(self): self.t = 0.0
    def now(self): return self.t
    def sleep(self, amount): self.t += amount


class FakeSDK:
    recovery_required = False
    def __init__(self, *, stall=False, fault_after_write=False):
        self.rows = {i: dict(position=500, goal=500, moving=0, torque=1,
                             fault=0, voltage=64, drive=0, speed=30) for i in range(1, 6)}
        self.writes = []
        self.stall = stall
        self.fault_after_write = fault_after_write
    def verify_codec(self): return {'ok': True}
    def read_axis(self, axis, clock, deadline):
        r = self.rows[axis]
        if axis == 2 and r['goal'] != r['position'] and not self.stall:
            r['position'] += 1 if r['goal'] > r['position'] else -1
            r['moving'] = int(r['position'] != r['goal'])
        if self.fault_after_write and self.writes and axis == 3:
            r['fault'] = 1
        return dict(r)
    def write_word(self, axis, address, value, clock, deadline):
        self.writes.append((axis, address, value))
        self.rows[axis]['goal'] = value
        self.rows[axis]['moving'] = int(value != self.rows[axis]['position'])
        if self.stall: self.rows[axis]['moving'] = 0


class JointStepTests(unittest.TestCase):
    def run_step(self, sdk, **kw):
        c = Clock()
        options = dict(axis=2, target=506, bounds=(490, 510), max_step=10,
                       camera_ok=lambda: True, stop_event=threading.Event(),
                       record=lambda _: None, clock=c.now, sleep=c.sleep,
                       timeout=5, stall_seconds=0.3)
        options.update(kw)
        return execute_joint_step(sdk, **options)

    def test_moves_to_target_and_holds_actual(self):
        sdk = FakeSDK()
        result = self.run_step(sdk)
        self.assertEqual(result['status'], 'target_observed')
        self.assertEqual(result['last_position'], 506)
        self.assertEqual(sdk.writes, [(2, 42, 506), (2, 42, 506)])
        self.assertFalse(result['physical_path_verified'])

    def test_hold_goal_is_distinct_from_final_position(self):
        sdk = FakeSDK()
        with patch('agv.task.visual_joint_step.hold_current_position', return_value={
                'status': 'goal_readback', 'position': 505, 'goal': 506, 'error': None}):
            result = self.run_step(sdk)
        self.assertEqual(result['last_position'], 505)
        self.assertEqual(result['hold_goal'], 506)

    def test_stall_holds_observed_not_commanded_goal(self):
        sdk = FakeSDK(stall=True)
        result = self.run_step(sdk)
        self.assertEqual(result['status'], 'stalled')
        self.assertEqual(sdk.writes[-1], (2, 42, 500))

    def test_missing_camera_does_not_move(self):
        sdk = FakeSDK()
        result = self.run_step(sdk, camera_ok=lambda: False)
        self.assertEqual(result['status'], 'observation_unavailable')
        self.assertFalse(sdk.writes)

    def test_onboard_camera_can_supply_successive_fresh_frames(self):
        sdk = FakeSDK()
        clock = Clock()
        counter = [0]
        def frame():
            counter[0] += 1
            return {'jpeg': b'\xff\xd8image\xff\xd9', 'received_at': clock.now(),
                    'sequence': counter[0]}
        result = execute_joint_step(sdk, axis=2, target=506, bounds=(490,510),
            max_step=10, camera_ok=None, observation_mode='onboard',
            onboard_frame=frame, stop_event=threading.Event(), record=lambda _:None,
            clock=clock.now, sleep=clock.sleep, stall_seconds=.3)
        self.assertEqual(result['status'], 'target_observed')
        self.assertEqual(sdk.writes[0], (2,42,506))

    def test_onboard_stale_frame_is_rejected_without_motion(self):
        sdk = FakeSDK()
        result = self.run_step(sdk, camera_ok=None, observation_mode='onboard',
            onboard_frame=lambda: {'jpeg': b'\xff\xd8x\xff\xd9',
                                    'received_at': -10, 'sequence': 1})
        self.assertEqual(result['status'], 'observation_unavailable')
        self.assertFalse(sdk.writes)

    def test_onboard_duplicate_sequence_is_rejected(self):
        sdk = FakeSDK()
        result = self.run_step(sdk, camera_ok=None, observation_mode='onboard',
            onboard_frame=lambda: {'jpeg': b'\xff\xd8x\xff\xd9',
                                    'received_at': 0, 'sequence': 1})
        self.assertEqual(result['status'], 'observation_unavailable')
        self.assertFalse(sdk.writes)

    def test_onboard_loss_after_write_holds_axis(self):
        sdk = FakeSDK()
        counter = [0]
        def frame():
            counter[0] += 1
            if sdk.writes: return None
            return {'jpeg': b'\xff\xd8x\xff\xd9', 'received_at': 0,
                    'sequence': counter[0]}
        result = self.run_step(sdk, camera_ok=None, observation_mode='onboard',
                               onboard_frame=frame)
        self.assertEqual(result['status'], 'observation_unavailable')
        self.assertEqual(sdk.writes[-1], (2,42,sdk.rows[2]['position']))

    def test_callback_cannot_hide_pose_change_before_command(self):
        sdk = FakeSDK()
        count = [0]
        def camera():
            count[0] += 1
            if count[0] == 3:
                sdk.rows[3]['goal'] = 510
            return True
        result = self.run_step(sdk, camera_ok=camera)
        self.assertEqual(result['status'], 'precondition_failed')
        self.assertFalse(sdk.writes)

    def test_stop_arriving_during_final_read_prevents_write(self):
        stop = threading.Event()
        class StoppingSDK(FakeSDK):
            def __init__(self):
                super().__init__(); self.scans = 0
            def read_axis(self, axis, clock, deadline):
                row = super().read_axis(axis, clock, deadline)
                if axis == 5:
                    self.scans += 1
                    if self.scans == 3: stop.set()
                return row
        sdk = StoppingSDK()
        result = self.run_step(sdk, stop_event=stop)
        self.assertEqual(result['status'], 'stopped')
        self.assertFalse(sdk.writes)

    def test_invalid_or_too_large_step_does_not_move(self):
        sdk = FakeSDK()
        result = self.run_step(sdk, target=530)
        self.assertEqual(result['status'], 'invalid_request')
        self.assertFalse(sdk.writes)

    def test_camera_loss_after_command_holds_current_position(self):
        sdk = FakeSDK()
        result = self.run_step(sdk, camera_ok=lambda: not sdk.writes)
        self.assertEqual(result['status'], 'observation_unavailable')
        self.assertEqual(sdk.writes[-1], (2, 42, sdk.rows[2]['position']))

    def test_high_drive_after_command_attempts_hold(self):
        class HighDrive(FakeSDK):
            def read_axis(self, axis, clock, deadline):
                row = super().read_axis(axis, clock, deadline)
                if axis == 2 and self.writes:
                    row['drive'] = 300
                return row
        sdk = HighDrive()
        result = self.run_step(sdk)
        self.assertEqual(result['status'], 'feedback_mismatch')
        self.assertEqual(sdk.writes[-1], (2, 42, sdk.rows[2]['position']))

    def test_other_axis_fault_holds_active_axis(self):
        sdk = FakeSDK(fault_after_write=True)
        result = self.run_step(sdk)
        self.assertEqual(result['status'], 'feedback_mismatch')
        self.assertEqual(sdk.writes[-1], (2, 42, sdk.rows[2]['position']))

    def test_q5_tolerance_is_explicit_and_does_not_change_default(self):
        for configured,expected in ((None,'feedback_mismatch'),({5:4},'target_observed')):
            with self.subTest(configured=configured):
                sdk=FakeSDK();write=sdk.write_word
                def changed(axis,address,value,clock,deadline):
                    write(axis,address,value,clock,deadline)
                    if (axis,address,value)==(2,42,506):sdk.rows[5]['position']=504
                sdk.write_word=changed
                result=self.run_step(sdk,inactive_tolerances=configured)
                self.assertEqual(result['status'],expected)

    def test_motion_deadline_starts_before_command_return_logging(self):
        sdk=FakeSDK();clock=Clock()
        def record(event):
            if event.get('kind')=='command_returned':clock.sleep(2)
        out=execute_joint_step(sdk,axis=2,target=506,bounds=(490,510),max_step=10,
            camera_ok=lambda:True,stop_event=threading.Event(),record=record,
            clock=clock.now,sleep=clock.sleep,timeout=1,stall_seconds=.3)
        self.assertEqual(out['status'],'timeout')
        self.assertFalse(out['physical_stop_verified'])


if __name__ == '__main__': unittest.main()
