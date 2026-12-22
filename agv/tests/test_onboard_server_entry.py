import unittest
import sys
import types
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
