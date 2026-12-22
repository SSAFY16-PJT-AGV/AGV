"""Offline tests; encoder simulation does not prove a safe physical grasp."""
import threading
import unittest

from agv.task.current_pose_gripper_step import close_step


class Clock:
    def __init__(self):
        self.t = 10.0

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


class FakeSDK:
    recovery_required = False

    def __init__(self):
        self.rows = {i: dict(position=p, goal=g, torque=1, fault=0,
                             voltage=65, drive=0, moving=0, speed=30)
                     for i, p, g in [(1, 588, 588), (2, 317, 317),
                                     (3, 566, 566), (4, 477, 477),
                                     (5, 788, 786)]}
        self.writes = []

    def verify_codec(self):
        return {'ok': True}

    def read_axis(self, axis, clock, deadline):
        row = self.rows[axis]
        if axis == 4 and row['position'] != row['goal']:
            row['position'] += 1 if row['goal'] > row['position'] else -1
        return dict(row)

    def write_word(self, axis, address, value, clock, deadline):
        self.writes.append((axis, address, value))
        self.rows[axis]['goal'] = value


class GripperStepTests(unittest.TestCase):
    def setUp(self):
        self.sdk, self.clock = FakeSDK(), Clock()
        self.stop = threading.Event()
        self.kw = dict(camera_ok=lambda: True, stop_event=self.stop,
                       clock=self.clock.now, sleep=self.clock.sleep)

    def test_closes_only_gripper_one_bounded_step_and_holds(self):
        result = close_step(self.sdk, target=461, **self.kw)
        self.assertEqual(result['status'], 'target_observed')
        self.assertEqual(self.sdk.writes[0], (4, 42, 461))
        self.assertTrue(all(axis == 4 and addr == 42 for axis, addr, _ in self.sdk.writes))
        self.assertFalse(result['grasp_verified'])

    def test_initial_camera_failure_sends_no_command(self):
        self.kw['camera_ok'] = lambda: False
        result = close_step(self.sdk, target=461, **self.kw)
        self.assertEqual(result['status'], 'observation_unavailable')
        self.assertEqual(self.sdk.writes, [])

    def test_unobserved_pose_sends_no_command(self):
        self.sdk.rows[3]['position'] = 570
        result = close_step(self.sdk, target=461, **self.kw)
        self.assertEqual(result['status'], 'precondition_failed')
        self.assertEqual(self.sdk.writes, [])

    def test_target_outside_initial_increment_sends_no_command(self):
        result = close_step(self.sdk, target=400, **self.kw)
        self.assertEqual(result['status'], 'precondition_failed')
        self.assertEqual(self.sdk.writes, [])

    def test_next_step_requires_and_uses_fresh_measured_gripper_state(self):
        self.sdk.rows[4].update(position=470, goal=470)
        result = close_step(self.sdk, target=454, expected_position=470,
                            expected_goal=470, **self.kw)
        self.assertEqual(result['status'], 'target_observed')
        self.assertEqual(self.sdk.writes[0], (4, 42, 454))

    def test_stale_expected_gripper_state_sends_no_command(self):
        self.sdk.rows[4].update(position=469, goal=469)
        result = close_step(self.sdk, target=454, expected_position=470,
                            expected_goal=470, **self.kw)
        self.assertEqual(result['status'], 'precondition_failed')
        self.assertEqual(self.sdk.writes, [])

    def test_next_step_cannot_skip_beyond_sixteen_ticks(self):
        self.sdk.rows[4].update(position=470, goal=470)
        result = close_step(self.sdk, target=450, expected_position=470,
                            expected_goal=470, **self.kw)
        self.assertEqual(result['status'], 'precondition_failed')
        self.assertEqual(self.sdk.writes, [])

    def test_camera_loss_after_write_replaces_active_goal_by_readback(self):
        def camera():
            return not self.sdk.writes
        self.kw['camera_ok'] = camera
        result = close_step(self.sdk, target=461, **self.kw)
        self.assertEqual(result['status'], 'observation_unavailable')
        self.assertEqual(len(self.sdk.writes), 2)
        self.assertEqual(self.sdk.rows[4]['goal'], self.sdk.rows[4]['position'])

    def test_other_joint_motion_stops_and_holds_gripper(self):
        write = self.sdk.write_word
        def move_other(axis, address, value, clock, deadline):
            write(axis, address, value, clock, deadline)
            if len(self.sdk.writes) == 1:
                self.sdk.rows[2]['moving'] = 1
        self.sdk.write_word = move_other
        result = close_step(self.sdk, target=461, **self.kw)
        self.assertEqual(result['status'], 'feedback_mismatch')
        self.assertEqual(len(self.sdk.writes), 2)
        self.assertEqual(self.sdk.writes[-1][0:2], (4, 42))

    def test_stationary_gripper_is_held_after_stall(self):
        read = self.sdk.read_axis
        def frozen(axis, clock, deadline):
            if axis == 4:
                return dict(self.sdk.rows[axis])
            return read(axis, clock, deadline)
        self.sdk.read_axis = frozen
        result = close_step(self.sdk, target=461, **self.kw)
        self.assertEqual(result['status'], 'stalled')
        self.assertEqual(self.sdk.writes[-1], (4, 42, 477))

    def test_ambiguous_write_attempts_hold_and_latches_recovery(self):
        write = self.sdk.write_word
        def lost_ack(axis, address, value, clock, deadline):
            write(axis, address, value, clock, deadline)
            if len(self.sdk.writes) == 1:
                raise IOError('write acknowledgement lost')
        self.sdk.write_word = lost_ack
        result = close_step(self.sdk, target=461, **self.kw)
        self.assertEqual(result['status'], 'communication_failed')
        self.assertTrue(self.sdk.recovery_required)
        self.assertEqual(len(self.sdk.writes), 2)

    def test_stop_before_start_sends_no_command(self):
        self.stop.set()
        result = close_step(self.sdk, target=461, **self.kw)
        self.assertEqual(result['status'], 'stopped')
        self.assertEqual(self.sdk.writes, [])


if __name__ == '__main__':
    unittest.main()
