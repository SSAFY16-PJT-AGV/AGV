# -*- coding: utf-8 -*-
"""Task-level timeout must not launch another arm operation."""
import unittest

from agv.task.executor import TaskExecutor
from agv.task.model import Task


class PendingArm(object):
    def __init__(self):
        self.commands = []
        self.result = None

    def start(self, cmd):
        self.commands.append(dict(cmd))

    def poll(self):
        return self.result

    def servo_angles(self):
        return {}


class Slot(object):
    center_mm = (1, 2, 3)
    yaw_deg = 0
    state = 'cube'


class ExecutorTimeoutTests(unittest.TestCase):
    def test_late_stage_cannot_consume_frames_after_timeout(self):
        from threading import Event
        from agv.task.onboard_arm_factory import make_onboard_arm
        from agv.tests.test_onboard_arm_factory import Controller, Frame
        entered, release = Event(), Event()
        controller = Controller()
        calls = []
        def stage(name, cmd, sample):
            calls.append(name)
            entered.set()
            release.wait(1)
            return {'status': 'observed'}
        controller.run_stage = stage
        executor, _ = self.make_executor()
        arm = executor.arm = make_onboard_arm(controller, controller.read_pose())
        executor._enter('act', 0)
        executor._plan = ('pick', Slot())
        executor._before = type('Before', (), {'pose': None})()
        executor.step(0, Frame())
        self.assertTrue(entered.wait(1))
        executor.step(.2, Frame())
        executor.step(2, Frame())
        executor.step(3, Frame())
        release.set()
        arm._th.join(1.5)
        self.assertFalse(arm._th.is_alive())
        self.assertEqual(['verify_empty'], calls)
        self.assertIsNone(arm.grip_fn.latest_frame())
        self.assertEqual(executor.phase, 'arm_timeout')

    def make_executor(self):
        arm = PendingArm()
        executor = TaskExecutor({}, None, None, arm, {'1': 0}, {'1': 20},
                                arm_timeout_s=1, perceive=lambda *args, **kwargs: None)
        executor.start(Task('load', 'N01', 1, 'cube'), 0)
        return executor, arm

    def test_timeout_latches_all_arm_phases_even_if_worker_later_returns(self):
        for phase in ('observe_pose', 'pan', 'act', 'drive_pose'):
            with self.subTest(phase=phase):
                executor, arm = self.make_executor()
                executor._enter(phase, 0)
                executor._after_phase = 'before'
                executor._plan = ('pick', Slot())
                executor._before = type('Before', (), {'pose': None})()
                self.assertIsNone(executor.step(0))
                self.assertEqual(len(arm.commands), 1)
                self.assertIsNone(executor.step(2))
                self.assertTrue(executor.busy)
                self.assertEqual(executor.info()['phase'], 'arm_timeout')
                arm.result = {'ok': True, 'reason': None}
                for now in (3, 10, 100):
                    self.assertIsNone(executor.step(now))
                self.assertEqual(len(arm.commands), 1)
                self.assertTrue(executor.busy)
                with self.assertRaises(RuntimeError):
                    executor.start(Task('observe', 'N01', None, None), 101)

    def test_non_timeout_completed_failure_still_returns_to_drive_pose(self):
        executor, arm = self.make_executor()
        self.assertIsNone(executor.step(0))
        arm.result = {'ok': False, 'reason': 'arm_unavailable'}
        self.assertIsNone(executor.step(.1))
        self.assertEqual(executor.info()['phase'], 'drive_pose')
        self.assertIsNone(executor.step(.2))
        self.assertEqual([cmd['op'] for cmd in arm.commands], ['observe', 'drive_pose'])
        arm.result = {'ok': True, 'reason': None}
        result = executor.step(.3)
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, 'arm_unavailable')
        self.assertFalse(executor.busy)

    def test_worker_reported_timeout_also_latches_without_followup_motion(self):
        executor, arm = self.make_executor()
        self.assertIsNone(executor.step(0))
        arm.result = {'ok': False, 'reason': 'timeout'}
        self.assertIsNone(executor.step(.1))
        self.assertEqual(executor.info()['phase'], 'arm_timeout')
        self.assertIsNone(executor.step(10))
        self.assertEqual([cmd['op'] for cmd in arm.commands], ['observe'])
        self.assertTrue(executor.busy)

    def test_late_worker_result_does_not_bypass_elapsed_deadline(self):
        executor, arm = self.make_executor()
        self.assertIsNone(executor.step(0))
        arm.result = {'ok': True, 'reason': None}
        self.assertIsNone(executor.step(2))
        self.assertEqual(executor.info()['phase'], 'arm_timeout')
        self.assertIsNone(executor.step(3))
        self.assertEqual([cmd['op'] for cmd in arm.commands], ['observe'])
        self.assertTrue(executor.busy)

    def test_real_threaded_arm_exception_latches_unknown_state(self):
        from agv.task.arm_driver import ThreadedArm
        events = []
        def failing_pose(angles):
            events.append('command_may_have_been_sent')
            raise IOError('acknowledgement unavailable')
        arm = ThreadedArm(failing_pose)
        executor = TaskExecutor({}, None, None, arm, {'1': 0}, {'1': 20},
                                arm_timeout_s=1, perceive=lambda *args, **kwargs: None)
        executor.start(Task('load', 'N01', 1, 'cube'), 0)
        self.assertIsNone(executor.step(0))
        arm._th.join(1)
        self.assertFalse(arm._th.is_alive())
        self.assertIsNone(executor.step(.1))
        self.assertEqual(executor.info()['phase'], 'arm_state_unknown')
        self.assertIsNone(executor.step(.2))
        self.assertEqual(events, ['command_may_have_been_sent'])
        self.assertTrue(executor.busy)

    def test_real_threaded_grip_exception_latches_unknown_state(self):
        from agv.task.arm_driver import ThreadedArm
        events = []
        def failing_grip(cmd):
            events.append(cmd['op'])
            raise IOError('physical state not known')
        arm = ThreadedArm(lambda _: None, grip_fn=failing_grip)
        executor = TaskExecutor({}, None, None, arm, {'1': 0}, {'1': 20},
                                arm_timeout_s=1, perceive=lambda *args, **kwargs: None)
        executor.start(Task('load', 'N01', 1, 'cube'), 0)
        executor._enter('act', 0)
        executor._plan = ('pick', Slot())
        executor._before = type('Before', (), {'pose': None})()
        self.assertIsNone(executor.step(0))
        arm._th.join(1)
        self.assertFalse(arm._th.is_alive())
        self.assertIsNone(executor.step(.1))
        self.assertEqual(executor.info()['phase'], 'arm_state_unknown')
        self.assertIsNone(executor.step(.2))
        self.assertEqual(events, ['pick'])
        self.assertTrue(executor.busy)

    def test_real_threaded_unavailable_grip_keeps_normal_failure_flow(self):
        from agv.task.arm_driver import ThreadedArm
        arm = ThreadedArm(lambda _: None)
        executor = TaskExecutor({}, None, None, arm, {'1': 0}, {'1': 20},
                                arm_timeout_s=1, perceive=lambda *args, **kwargs: None)
        executor.start(Task('load', 'N01', 1, 'cube'), 0)
        executor._enter('act', 0)
        executor._plan = ('pick', Slot())
        executor._before = type('Before', (), {'pose': None})()
        self.assertIsNone(executor.step(0))
        arm._th.join(1)
        self.assertFalse(arm._th.is_alive())
        self.assertIsNone(executor.step(.1))
        self.assertEqual(executor.info()['phase'], 'look_after')
        self.assertEqual(executor._fail, 'arm_unavailable')

    def test_link_keeps_order_pending_and_rejects_new_order_after_timeout(self):
        import json
        import os
        from agv.link import FakeLink, LinkController
        from agv.nav import NavMap, Navigator
        executor, arm = self.make_executor()
        path = os.path.join(os.path.dirname(__file__), '..', '..', 'maps', 'mat_ssafy_v3.json')
        navmap = NavMap.load(path)
        nav = Navigator(navmap, start='N01', hold_at_end=True)
        link = FakeLink('sim')
        controller = LinkController(link, nav, navmap.raw, start_node='N01', tasks=executor)
        controller.runner = type('Runner', (), {'state': 'hold', 'hold_reason': 'nav_hold',
                                                'finished': False})()
        existing = {'order_id': 'existing', 'seq': 1, 'map_id': controller.book.map_ref,
                    'nodes': ['N01', 'D01'], 'released_until': 'D01',
                    'action_at_end': {'type': 'none'}}
        controller.book.commit(controller.book.check(existing))
        controller._task = {'order': {'order_id': 'existing'}, 'task': executor.task}
        controller._step_task(0, None)
        controller._step_task(2, None)
        self.assertEqual(controller.status(), 'WORKING')
        self.assertIsNotNone(controller._task)
        self.assertFalse(controller.book.finished)
        order = {'order_id': 'next', 'seq': 1, 'map_id': controller.book.map_ref,
                 'nodes': ['N01', 'D01'], 'released_until': 'D01',
                 'action_at_end': {'type': 'none'}}
        controller._handle(json.dumps(order).encode('utf-8'))
        self.assertEqual(controller.rejected['reason'], 'previous order existing is not finished')
        self.assertEqual(controller.book.current['order_id'], 'existing')
        self.assertEqual(controller.runner.state, 'hold')
        self.assertEqual([cmd['op'] for cmd in arm.commands], ['observe'])
        self.assertEqual(link.tasks, [])


if __name__ == '__main__':
    unittest.main()
