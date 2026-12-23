import unittest
import sys
import types
import os
import json
from pathlib import Path
from unittest.mock import patch
from unittest.mock import Mock

from agv.task.onboard_server_entry import run_server_with_owner, check_exclusive
from agv.task.onboard_server_owner import OnboardServerOwner


class Port:
    def __init__(self): self.closed = False
    def close(self): self.closed = True


class Controller:
    def __init__(self, stop, torque=1): self.stop, self.torque = stop, torque
    def _stationary(self):
        if not self.torque: raise ValueError('torque disabled')
    def read_pose(self): return {'1': 0, '5': 0}
    def move_pose(self, angles): pass
    def run_stage(self, name, command, sample): return {'status': 'observed'}


class ServerEntryTests(unittest.TestCase):
    def test_profiled_entry_constructs_shared_controller_and_hold_ownership(self):
        import agv
        from agv.task import onboard_server_entry as entry
        from agv.tests.test_carry_servo import Bus
        from agv.tests.test_carry_gripper import profiles
        config = Path(__file__).resolve().parents[1] / 'config' / 'robots' / 'physical-1'
        with (config / 'carry.json').open(encoding='utf8') as f: carry = json.load(f)
        with (config / 'arc_shelf.json').open(encoding='utf8') as f: shelves = json.load(f)
        from agv.task.carry_paths import plan
        route = plan(carry, shelves, 'N02', 1, 'to_grasp')
        calibration = {'robot': 'physical-1', 'loaded_paths_verified': True, 'camera_min': 754,
                       'verified_routes': [{'op': 'pick', 'item': 'egg', 'shelf': 'N02', 'slot': 1,
                                            'carry': route['start'], 'grasp': route['end']}]}
        state = {'opened': False}
        class FakePort:
            def __init__(self):
                self.port = types.SimpleNamespace(ser=types.SimpleNamespace(fileno=lambda: 9))
            def close(self): state['opened'] = False
        def open_port(scs, device):
            state['opened'] = True
            return FakePort()
        def holders(device):
            return ['/proc/%d/fd/9' % os.getpid()] if state['opened'] else []
        bus = Bus()
        bus.verify_codec = lambda: {'ok': True}
        scs = types.SimpleNamespace(PacketHandler=lambda version: object())
        def server(argv, task_controller):
            self.assertTrue(task_controller.requires_task_permit)
            self.assertTrue(task_controller.direct_taught_tasks)
            self.assertTrue(task_controller._controller.hold_permitted())
            self.assertTrue(task_controller._controller.gripper.hold_permitted())
            if task_controller._controller.servo_only:
                self.assertFalse(task_controller.needs_task_frame)
                self.assertEqual({'method': 'servo_feedback', 'payload_confirmed': False},
                                 task_controller.task_verification)
            self.assertIn('--tasks', argv)
            return 7
        with patch.object(agv, 'explore', types.SimpleNamespace(main=server), create=True), \
             patch('agv.tools.teach_shelf.load_sdk', return_value=scs), \
             patch('agv.task.field_owner.port_holders', side_effect=holders), \
             patch.object(entry, 'open_physical_port', side_effect=open_port), \
             patch('agv.task.servo_init_controller.SDKAdapter', return_value=bus):
            result = entry.run_profiled_carry_server([], str(config / 'carry.json'),
                str(config / 'arc_shelf.json'), profiles(), lambda *a: True,
                lambda *a: True, lambda: True, calibration, enabled=True)
            result_auto = entry.run_autonomous_carry_server([], str(config / 'carry.json'),
                str(config / 'arc_shelf.json'), profiles(), calibration, enabled=True)
        self.assertEqual(7, result)
        self.assertEqual(7, result_auto)
        self.assertFalse(state['opened'])

    def test_open_requests_tty_lock_without_invalid_root_second_open_probe(self):
        from agv.task.onboard_server_entry import open_physical_port
        calls = []
        fake_fcntl = types.SimpleNamespace(ioctl=lambda fd, request: calls.append((fd, request)))
        fake_termios = types.SimpleNamespace(TIOCEXCL=11, TIOCNXCL=12)
        port = types.SimpleNamespace(is_open=False, ser=types.SimpleNamespace(fileno=lambda: 9))
        def configure(baud):
            port.is_open = True
            return True
        def close():
            port.is_open = False
        port.setBaudRate, port.closePort = configure, close
        with patch.dict(sys.modules, {'fcntl': fake_fcntl, 'termios': fake_termios}):
            with patch('agv.task.onboard_server_entry.os.O_NOCTTY', 0, create=True), patch('agv.task.onboard_server_entry.os.O_NONBLOCK', 0, create=True), patch('agv.task.onboard_server_entry.os.open', side_effect=AssertionError('root probe')):
                opened = open_physical_port(types.SimpleNamespace(PortHandler=lambda device: port))
                self.assertEqual(calls, [(9, 11)])
                opened.close()
        self.assertEqual(calls, [(9, 11), (9, 12)])

    def test_exclusivity_check_rejects_a_successful_second_open(self):
        calls = []
        with self.assertRaisesRegex(RuntimeError, 'second open succeeded'):
            check_exclusive(lambda: 42, lambda fd: calls.append(fd))
        self.assertEqual(calls, [42])

    def test_exclusivity_check_accepts_only_busy_error(self):
        import errno
        def busy(): raise OSError(errno.EBUSY, 'busy')
        self.assertIsNone(check_exclusive(busy, lambda fd: None))
        def denied(): raise OSError(errno.EACCES, 'denied')
        with self.assertRaises(OSError): check_exclusive(denied, lambda fd: None)

    def test_start_creates_controller_and_supplies_it_to_server_main(self):
        port = Port()
        owner = OnboardServerOwner(lambda: port, lambda p, stop: Controller(stop))
        seen = []
        def main(argv, task_controller=None):
            seen.append((argv, task_controller.read_pose(), port.closed))
            return 7
        self.assertEqual(run_server_with_owner(main, ['--tasks'], owner), 7)
        self.assertEqual(seen, [(['--tasks'], {'1': 0, '5': 0}, False)])
        self.assertTrue(port.closed)

    def test_start_refuses_disabled_torque_and_does_not_call_server(self):
        port = Port()
        owner = OnboardServerOwner(lambda: port, lambda p, stop: Controller(stop, torque=0))
        main = Mock()
        with self.assertRaisesRegex(ValueError, 'torque disabled'):
            run_server_with_owner(main, [], owner)
        main.assert_not_called()
        self.assertTrue(port.closed)

    def test_main_error_closes_owner(self):
        port = Port()
        owner = OnboardServerOwner(lambda: port, lambda p, stop: Controller(stop))
        main = Mock(side_effect=RuntimeError('server failure'))
        with self.assertRaisesRegex(RuntimeError, 'server failure'):
            run_server_with_owner(main, [], owner)
        self.assertTrue(port.closed)


if __name__ == '__main__': unittest.main()
