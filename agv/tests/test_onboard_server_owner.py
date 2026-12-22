import threading
import unittest

from agv.task.onboard_server_owner import OnboardServerOwner, SerializedSDK


class FakePort:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class FakeController:
    def __init__(self, stop, ready=True):
        self.stop = stop
        self.ready = ready

    def _stationary(self):
        if not self.ready:
            raise ValueError('torque disabled')

    def read_pose(self):
        return {'1': 0, '5': 0}

    def move_pose(self, angles):
        return angles

    def run_stage(self, name, cmd, sample):
        return {'status': 'observed'}


class ServerOwnerTest(unittest.TestCase):
    def test_failed_owner_is_unavailable_even_if_port_close_raises(self):
        for broken_close in (False, True):
            port = FakePort()
            if broken_close:
                def fail_close():
                    raise OSError('failed close')
                port.close = fail_close
            owner = OnboardServerOwner(lambda: port, lambda p, s: FakeController(s, ready=False))
            with self.assertRaises((ValueError, OSError)):
                owner.__enter__()
            with self.assertRaises(RuntimeError):
                owner.read_pose()
            with self.assertRaises(RuntimeError):
                owner.run_stage('verify_empty', {}, {})
            with self.assertRaises(RuntimeError):
                owner.__enter__()

    def test_sdk_transactions_from_different_threads_do_not_overlap(self):
        entered, release, second_entered = threading.Event(), threading.Event(), threading.Event()
        class RawSDK:
            recovery_required = False
            def read_axis(self, axis, clock, deadline):
                if axis == 1:
                    entered.set()
                    release.wait(2)
                else:
                    second_entered.set()
                return {'axis': axis}
        sdk = SerializedSDK(RawSDK())
        one = threading.Thread(target=lambda: sdk.read_axis(1, None, None))
        two = threading.Thread(target=lambda: sdk.read_axis(2, None, None))
        one.start()
        self.assertTrue(entered.wait(1))
        two.start()
        self.assertFalse(second_entered.wait(.05))
        release.set()
        one.join(1)
        two.join(1)
        self.assertTrue(second_entered.is_set())

    def test_automatically_builds_one_controller_and_closes_port(self):
        port = FakePort()
        with OnboardServerOwner(lambda: port, lambda p, stop: FakeController(stop)) as owner:
            self.assertEqual(owner.read_pose(), {'1': 0, '5': 0})
            self.assertFalse(port.closed)
        self.assertTrue(port.closed)
        self.assertTrue(owner.stop.is_set())

    def test_disabled_torque_closes_port_and_never_enters(self):
        port = FakePort()
        with self.assertRaisesRegex(ValueError, 'torque disabled'):
            with OnboardServerOwner(lambda: port, lambda p, stop: FakeController(stop, False)):
                self.fail('must not start with disabled torque')
        self.assertTrue(port.closed)

    def test_shutdown_does_not_close_port_while_stage_is_active(self):
        port = FakePort()
        entered, release = threading.Event(), threading.Event()
        class Blocking(FakeController):
            def run_stage(self, name, cmd, sample):
                entered.set()
                release.wait(2)
                return {'status': 'observed'}
        owner = OnboardServerOwner(lambda: port, lambda p, stop: Blocking(stop), shutdown_timeout=.02)
        owner.__enter__()
        thread = threading.Thread(target=lambda: owner.run_stage('x', {}, {}))
        thread.start()
        self.assertTrue(entered.wait(1))
        with self.assertRaisesRegex(RuntimeError, 'still active'):
            owner.__exit__(None, None, None)
        self.assertTrue(owner.stop.is_set())
        self.assertFalse(port.closed)
        release.set()
        thread.join(1)
        owner.close()
        self.assertTrue(port.closed)


if __name__ == '__main__':
    unittest.main()
