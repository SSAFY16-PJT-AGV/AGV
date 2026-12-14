import threading
import unittest
from unittest.mock import patch

from agv.task.onboard_gripper_step import close_step
from agv.tests.test_current_pose_gripper_step import FakeSDK, Clock


class OnboardGripperStepTests(unittest.TestCase):
    def setUp(self):
        self.sdk, self.clock = FakeSDK(), Clock()
        self.pose = {1: {'position': 540, 'goal': 540}, 2: {'position': 329, 'goal': 329},
                     3: {'position': 552, 'goal': 552}, 5: {'position': 817, 'goal': 815}}
        for axis, state in self.pose.items(): self.sdk.rows[axis].update(state)
        self.sdk.rows[4].update(position=467, goal=467)
        self.kw = dict(target=451, expected_position=467, expected_goal=467,
                       expected_axes=self.pose, camera_ok=lambda:True, stop_event=threading.Event(),
                       clock=self.clock.now, sleep=self.clock.sleep)

    def test_observed_pose_uses_only_gripper_within_existing_limits(self):
        result = close_step(self.sdk, **self.kw)
        self.assertEqual(result['status'], 'target_observed')
        self.assertTrue(all(axis == 4 and addr == 42 for axis, addr, _ in self.sdk.writes))

    def test_q1_outside_existing_bounds_never_moves(self):
        self.pose[1] = {'position': 649, 'goal': 649}
        self.sdk.rows[1].update(self.pose[1])
        self.assertEqual(close_step(self.sdk, **self.kw)['status'], 'precondition_failed')
        self.assertEqual(self.sdk.writes, [])

    def test_stale_arm_pose_never_moves(self):
        self.sdk.rows[2]['position'] = 333
        self.assertEqual(close_step(self.sdk, **self.kw)['status'], 'precondition_failed')
        self.assertEqual(self.sdk.writes, [])

    def test_axis_five_within_existing_bounds_may_vary_between_reads(self):
        self.pose[5]['position'] = 815
        self.sdk.rows[5]['position'] = 818
        result = close_step(self.sdk, **self.kw)
        self.assertEqual(result['status'], 'target_observed')
        self.assertTrue(all(axis == 4 for axis, _, _ in self.sdk.writes))

    def test_axis_five_current_value_outside_existing_bounds_never_moves(self):
        self.pose[5]['position'] = 818
        self.sdk.rows[5]['position'] = 820
        result = close_step(self.sdk, **self.kw)
        self.assertEqual(result['status'], 'precondition_failed')
        self.assertEqual(self.sdk.writes, [])

    def test_target_step_limit_never_moves(self):
        self.kw['target'] = 440
        self.assertEqual(close_step(self.sdk, **self.kw)['status'], 'precondition_failed')
        self.assertEqual(self.sdk.writes, [])

    def test_hold_goal_is_reported_separately_from_position(self):
        with patch('agv.task.onboard_gripper_step.hold_current_position', return_value={
                'status':'goal_readback', 'position':452, 'goal':451}):
            result=close_step(self.sdk, **self.kw)
        self.assertEqual(result['last_position'], 452)
        self.assertEqual(result['hold_goal'], 451)
