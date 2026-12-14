import unittest
from types import SimpleNamespace
from unittest.mock import patch

from agv.task.onboard_arm_factory import make_onboard_arm


class Frame:
    def copy(self): return Frame()


class Controller:
    def __init__(self): self.events = []; self.arm = None
    def move_pose(self, angles): self.events.append(('pose', angles))
    def read_pose(self): return {'1': 12, '5': 0}
    def run_stage(self, stage, cmd, sample):
        self.events.append((stage, cmd['op']))
        self.arm.offer_frame(Frame())
        return {'status': 'observed'}


class ArmFactoryTests(unittest.TestCase):
    def test_link_setup_passes_controller_to_task_builder_without_real_server(self):
        from agv.explore import _start_link
        import inspect
        self.assertIn('controller', inspect.signature(_start_link).parameters)
        controller = Controller()
        a = SimpleNamespace(mqtt_host=None, mqtt_port=None, settings=None, tasks=True)
        cfg = {'link': {}, 'robot': {'id': 'agv1'}}
        settings = {'host': 'unused', 'port': 1883, 'username': None, 'password': None,
                    'tls_ca': None, 'keepalive': 30}
        class StopHere(Exception): pass
        with patch('agv.link.settings_from', return_value=settings), \
             patch('agv.link.MqttLink') as mqtt, \
             patch('agv.explore._make_tasks', side_effect=StopHere) as build:
            mqtt.return_value.start.return_value = object()
            with self.assertRaises(StopHere):
                _start_link(a, cfg, None, None, None, None, controller=controller)
        self.assertIs(build.call_args.kwargs['controller'], controller)

    def test_pose_and_pick_use_the_same_explicit_controller(self):
        controller = Controller()
        arm = make_onboard_arm(controller, {'1': 0, '5': 0})
        controller.arm = arm
        arm.start({'op': 'observe', 'servo_angles': {'1': 12, '5': 0}})
        arm._th.join(1)
        self.assertEqual(arm.poll(), {'ok': True, 'reason': None})
        self.assertEqual(arm.servo_angles(), {'1': 12, '5': 0})
        arm.offer_frame(Frame())
        arm.start({'op': 'pick', 'slot': 1})
        arm._th.join(1)
        self.assertEqual(arm.poll(), {'ok': True, 'reason': None})
        self.assertEqual([e[0] for e in controller.events],
                         ['pose', 'verify_empty', 'raise_clearance', 'find_target',
                          'align', 'approach', 'close', 'lift', 'verify_lift'])

    def test_controller_must_implement_all_three_operations(self):
        with self.assertRaises(ValueError): make_onboard_arm(object(), {})

    def test_task_builder_can_use_shared_controller(self):
        from agv.explore import _make_tasks
        controller = Controller()
        cfg = {'observe_pose': {'servo_angles': {'1': 12}}}
        with patch('agv.perception.shelf.load_config', return_value=cfg), \
             patch('agv.perception.shelf.camera_from_config', return_value='cam'), \
             patch('agv.perception.shelf.ShelfLayout', return_value='layout'), \
             patch('agv.arm.saved_pose', return_value={'1': 0, '5': 0}), \
             patch('agv.task.TaskExecutor') as executor:
            _make_tasks(SimpleNamespace(), {}, 'agv1', lambda *a, **k: None, controller=controller)
        arm = executor.call_args[0][3]
        self.assertIn('arm_timeout_s', executor.call_args.kwargs)
        self.assertEqual(executor.call_args.kwargs['arm_timeout_s'], 240.0)
        self.assertEqual(executor.call_args[0][4], {'1': 12, '5': 0})
        controller.arm = arm
        arm.offer_frame(Frame())
        arm.start({'op': 'pick', 'slot': 1})
        arm._th.join(1)
        self.assertEqual(arm.poll(), {'ok': True, 'reason': None})
        self.assertEqual([e[0] for e in controller.events],
                         ['verify_empty', 'raise_clearance', 'find_target', 'align',
                          'approach', 'close', 'lift', 'verify_lift'])
