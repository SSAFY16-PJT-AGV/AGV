import unittest
import json
import time
from pathlib import Path
from types import SimpleNamespace

from agv.link.controller import LinkController
from agv.task.carry_executor import CarryTaskExecutor
from agv.task.model import Task


class Arm:
    def __init__(self):
        self.commands, self.frames = [], []
        self.result = None
        self.cancelled = False
    def offer_frame(self, frame): self.frames.append(frame)
    def start(self, cmd): self.commands.append(dict(cmd))
    def poll(self):
        result, self.result = self.result, None
        return result
    def cancel_pending(self): self.cancelled = True


class ExecutorTest(unittest.TestCase):
    def setUp(self):
        self.arm = Arm()
        self.executor = CarryTaskExecutor(self.arm, {'N02': [5, 6, 7, 8]}, 10)

    def test_server_pick_then_place_uses_taught_command_without_shelf_observation(self):
        ex = self.executor
        ex.start(Task('load', 'N02', 2, 'milk'), 0)
        self.assertIsNone(ex.step(0, 'camera-frame'))
        self.assertEqual([{'op': 'pick', 'shelf': 'N02', 'slot': 2,
                           'slot_id': 6, 'item': 'milk'}], self.arm.commands)
        self.arm.result = {'ok': True, 'reason': None}
        result = ex.step(1, 'new-camera-frame')
        self.assertTrue(result.ok)
        self.assertEqual('milk', result.carrying)
        self.assertIsNone(result.before)
        self.assertIsNone(result.after)
        ex.start(Task('unload', 'N02', 3, 'milk'), 2)
        ex.step(2, 'frame')
        self.assertEqual('place', self.arm.commands[-1]['op'])
        self.arm.result = {'ok': True, 'reason': None}
        self.assertIsNone(ex.step(3).carrying)

    def test_timeout_reports_failure_once_and_never_accepts_late_success(self):
        self.executor.start(Task('load', 'N02', 1, 'egg'), 0)
        self.executor.step(0, 'frame')
        self.executor.step(11, 'frame')
        self.assertTrue(self.arm.cancelled)
        self.assertEqual('timeout', self.executor.failure_report().reason)
        self.assertIsNone(self.executor.failure_report())
        self.arm.result = {'ok': True}
        self.assertIsNone(self.executor.step(12, 'frame'))
        self.assertTrue(self.executor.busy)

    def test_no_item_or_empty_unload_fails_without_arm_motion(self):
        self.executor.start(Task('load', 'N02', 1, None), 0)
        self.assertEqual('bad_task', self.executor.step(0).reason)
        self.executor.start(Task('unload', 'N02', 1, 'egg'), 1)
        self.assertEqual('not_carrying', self.executor.step(1).reason)
        self.assertEqual([], self.arm.commands)

    def test_servo_only_executor_does_not_consume_camera_frames(self):
        self.executor.use_frames = False
        self.executor.start(Task('load', 'N02', 1, 'egg'), 0)
        self.executor.step(0, object())
        self.assertEqual([], self.arm.frames)

    def test_unknown_reports_failure_without_releasing_order(self):
        self.executor.start(Task('load', 'N02', 1, 'egg'), 0)
        self.executor.step(0, 'frame')
        self.arm.result = {'ok': False, 'reason': 'arm_state_unknown'}
        self.executor.step(1, 'frame')
        self.assertEqual('arm_state_unknown', self.executor.failure_report().reason)
        self.assertTrue(self.executor.busy)


class ResultPublishTest(unittest.TestCase):
    def test_unknown_is_reported_as_failure_but_order_remains_latched(self):
        ex = CarryTaskExecutor(Arm(), {'N02': [5, 6, 7, 8]})
        task = Task('load', 'N02', 1, 'egg')
        ex.start(task, 0)
        ex.step(0, 'frame')
        ex.arm.result = {'ok': False, 'reason': 'arm_state_unknown'}
        ctl = LinkController.__new__(LinkController)
        ctl.tasks, ctl.session, ctl._msg_n, ctl.error = ex, 'session', 0, None
        ctl._task = {'order': {'order_id': 'order', 'map_id': 'map'}, 'task': task}
        messages = []
        ctl.link = SimpleNamespace(publish_task=lambda msg: messages.append(msg) or True)
        finished = []
        ctl.book = SimpleNamespace(mark_finished=lambda: finished.append(True))
        ctl._step_task(1, 'frame')
        ctl._step_task(2, 'frame')
        self.assertEqual(1, len(messages))
        self.assertEqual(('failed', 'arm_state_unknown'),
                         (messages[0]['result'], messages[0]['reason']))
        self.assertEqual('arm_state_unknown', ctl.error)
        self.assertEqual([], finished)
        self.assertIsNotNone(ctl._task)

    def test_retry_uses_same_event_id_and_does_not_finish_until_queued(self):
        ex = CarryTaskExecutor(Arm(), {'N02': [5, 6, 7, 8]},
                               verification={'method': 'servo_feedback', 'payload_confirmed': False})
        arm = ex.arm
        task = Task('load', 'N02', 1, 'egg')
        ex.start(task, 0)
        ex.step(0, 'frame')
        arm.result = {'ok': True}
        ctl = LinkController.__new__(LinkController)
        ctl.tasks, ctl.session, ctl._msg_n = ex, 'session', 0
        ctl._task = {'order': {'order_id': 'order', 'map_id': 'map'}, 'task': task}
        messages = []
        def publish(msg):
            messages.append(msg)
            return len(messages) > 1
        ctl.link = SimpleNamespace(publish_task=publish)
        finished = []
        ctl.book = SimpleNamespace(mark_finished=lambda: finished.append(True))
        ctl._step_task(1, 'frame')
        self.assertEqual([], finished)
        ctl._step_task(2, 'frame')
        self.assertEqual([True], finished)
        self.assertEqual(messages[0], messages[1])
        self.assertEqual('done', messages[0]['result'])
        self.assertIsNone(messages[0]['shelf_state'])
        self.assertEqual({'method': 'servo_feedback', 'payload_confirmed': False},
                         messages[0]['verification'])

    def test_fake_server_to_servo_pick_and_place_results(self):
        from agv.link.task_msgs import decode_action
        from agv.task.carry_servo import CarryServoController
        from agv.task.onboard_arm_factory import make_onboard_arm
        from agv.task.onboard_server_owner import OnboardServerOwner
        from agv.tests.test_carry_servo import Bus

        config = Path(__file__).resolve().parents[1] / 'config' / 'robots' / 'physical-1'
        with (config / 'carry.json').open(encoding='utf-8') as f: carry = json.load(f)
        with (config / 'arc_shelf.json').open(encoding='utf-8') as f: shelves = json.load(f)
        bus = Bus()
        class Port:
            def close(self): pass
        def make(port, stop):
            def grip(action, cmd, sample, live):
                self.assertTrue(live())
                bus.write_word(4, 42, 389 if action == 'close' else 487, time.monotonic,
                               time.monotonic() + .5)
                return True
            return CarryServoController(bus, stop, carry, shelves, grip,
                                        lambda *a: True, lambda *a: True, lambda: True,
                                        754, route_allowed=lambda cmd: True)
        class Frame:
            def copy(self): return self
        with OnboardServerOwner(Port, make) as owner:
            owner.bind_task_permit(lambda: True)
            arm = make_onboard_arm(owner, owner.read_pose())
            ex = CarryTaskExecutor(arm, {'N02': [5, 6, 7, 8]})
            ctl = LinkController.__new__(LinkController)
            ctl.tasks, ctl.session, ctl._msg_n = ex, 'session', 0
            sent, finished = [], []
            ctl.link = SimpleNamespace(publish_task=lambda msg: sent.append(msg) or True)
            ctl.book = SimpleNamespace(mark_finished=lambda: finished.append(True))
            for index, action in enumerate(('load', 'unload')):
                navmap = SimpleNamespace(kind=lambda node: 'spur_end', spur_parent=lambda node: 'N02')
                task = decode_action({'type': action, 'shelf': 'N02', 'slot': 1, 'item': 'egg'},
                                     ['N02', 'D02'], navmap, ex.slot_of)
                ex.start(task, time.time())
                ctl._task = {'order': {'order_id': 'order' + str(index), 'map_id': 'map'}, 'task': task}
                deadline = time.monotonic() + 5
                while ctl._task is not None and time.monotonic() < deadline:
                    ctl._step_task(time.time(), Frame())
                    time.sleep(.02)
                self.assertIsNone(ctl._task)
            self.assertEqual(['done', 'done'], [msg['result'] for msg in sent])
            self.assertEqual(['egg', None], [msg['carrying'] for msg in sent])
            self.assertEqual(['load', 'unload'], [msg['action'] for msg in sent])
            self.assertTrue(all(msg['shelf_state'] is None for msg in sent))


if __name__ == '__main__':
    unittest.main()
