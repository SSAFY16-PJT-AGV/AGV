"""Fake clock, link and motor recorder. No broker, devices, or network."""
import ast
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from field02 import drive_watch as module


FORWARD = (.30, .30)
LEFT = (-.22, .22)
ZERO = (0., 0.)


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.
        self.enterContext(patch.object(module, 'time', SimpleNamespace(monotonic=lambda: self.now)))
        self.enterContext(patch('socket.socket', side_effect=AssertionError('no sockets')))
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('no processes')))

    def begin(self, seconds=20., threaded=False):
        self.now = 0.
        self.motors = Mock()
        self.link = SimpleNamespace(connected=True, hold_ready=True, _disconnect_generation=0,
                                    _connection_generation=1, _route_holds=[],
                                    disconnect_pending=Mock(return_value=False),
                                    disconnect_generation=Mock(side_effect=AssertionError('MQTT lock')))
        self.runner = SimpleNamespace(_sent=FORWARD, stall=SimpleNamespace(stalled=False, boost=1.))
        self.ctl = SimpleNamespace(error=None, rejected=None, _route_hold=False,
                                   _seen_disconnect_generation=0, runner=self.runner)
        if threaded:
            watch = module.DriveWatch(self.motors, self.link, self.ctl, seconds)
        else:
            with patch.object(module.threading, 'Thread'):
                watch = module.DriveWatch(self.motors, self.link, self.ctl, seconds)
        self.watch = watch
        self.addCleanup(watch.close)
        return watch

    def send(self, pair):
        self.runner._sent = pair
        return self.watch.send(*pair)

    def assert_stopped(self):
        self.assertTrue(self.watch.done.is_set())
        self.assertTrue(self.watch.reason)
        self.motors.stop.assert_called()
        count = self.motors.set.call_count
        why = self.watch.reason
        with self.assertRaises(RuntimeError):
            self.send(FORWARD)
        self.assertEqual(self.watch.reason, why)
        self.assertEqual(self.motors.set.call_count, count)
        self.link.disconnect_generation.assert_not_called()

    def test_output_envelope_explicit_braking_and_no_rearm_after_close(self):
        self.begin()
        for pair in (LEFT, LEFT, ZERO, (.10, .38), (.45, .45), ZERO):
            self.now += .04
            self.send(pair)
        self.assertEqual([c.args for c in self.motors.set.call_args_list],
                         [LEFT, LEFT, (.10, .38), (.45, .45)])
        self.assertEqual(self.motors.stop.call_count, 2)
        self.watch.close()
        self.assert_stopped()

    def test_invalid_reversed_and_slightly_boosted_pairs_never_reach_adapter(self):
        for pair in ((.22,-.22), (-.221,.221), (.30,0.), (0.,.30), (-.10,-.10),
                     (.099,.30), (.451,.30), (.10,.381), (False,0.),
                     (float('nan'),.30), (float('inf'),.30)):
            with self.subTest(pair=pair):
                self.begin()
                with self.assertRaises(RuntimeError):
                    self.send(pair)
                self.motors.set.assert_not_called()
                self.assert_stopped()
        for cause in ('mismatch', 'boost', 'stall'):
            self.begin()
            if cause == 'mismatch':
                self.runner._sent = (.25,.25)
            elif cause == 'boost':
                self.runner.stall.boost = 1.04
            else:
                self.runner.stall.stalled = True
            with self.assertRaises(RuntimeError):
                self.watch.send(*FORWARD)
            self.motors.set.assert_not_called()
            self.assert_stopped()

    def test_link_or_controller_changes_stop_and_remain_latched_after_recovery(self):
        for target, name, bad in (
                ('link', 'connected', False), ('link', 'hold_ready', False),
                ('link', '_disconnect_generation', 1), ('link', '_connection_generation', 3),
                ('link', 'disconnect_pending', lambda: True), ('link', '_route_holds', [{}]),
                ('ctl', '_route_hold', True), ('ctl', 'error', 'failed'), ('ctl', 'rejected', {}),
                ('ctl', '_strict_disconnect_latched', True)):
            with self.subTest(name=name):
                self.begin()
                self.send(FORWARD)
                obj = getattr(self, target)
                prior = getattr(obj, name, False)
                setattr(obj, name, bad)
                with self.assertRaises(RuntimeError):
                    self.watch.check()
                setattr(obj, name, prior)
                self.assert_stopped()

    def test_monitor_deadlines_and_dispatch_gap_do_not_refresh_on_poll(self):
        self.begin()
        self.now = .14
        self.watch.check()
        self.assertEqual(self.watch.last, 0.)
        self.now = .15
        with self.assertRaisesRegex(RuntimeError, 'dispatch gap'):
            self.send(FORWARD)
        self.motors.set.assert_not_called()
        self.assert_stopped()
        self.begin(seconds=.20)
        self.now = .12
        self.send(FORWARD)
        self.now = .20
        with self.assertRaisesRegex(RuntimeError, 'deadline'):
            self.send(FORWARD)
        self.assert_stopped()

    def test_slow_motor_write_keeps_prior_dispatch_deadline(self):
        self.begin()
        self.now = .02
        self.send(FORWARD)
        self.now = .15
        self.motors.set.side_effect = lambda *args: setattr(self, 'now', .18)
        with self.assertRaisesRegex(RuntimeError, 'dispatch gap'):
            self.send(FORWARD)
        self.assertEqual(self.watch.last, .02)
        self.assert_stopped()

    def test_controller_error_or_io_failure_during_dispatch_brakes(self):
        for cause in ('rejected', 'io'):
            self.begin()
            self.motors.set.side_effect = (lambda *args: setattr(self.ctl,'rejected','bad order')) \
                if cause == 'rejected' else OSError('write failed')
            with self.assertRaises((RuntimeError, OSError)):
                self.send(FORWARD)
            self.assert_stopped()

    def test_pivot_eight_seconds_and_no_second_pivot_after_braking(self):
        self.begin()
        for i in range(80):
            self.now = i/10.
            self.send(LEFT)
        self.now = 8.
        with self.assertRaisesRegex(RuntimeError, 'pivot deadline'):
            self.send(LEFT)
        self.assert_stopped()
        self.begin()
        self.send(LEFT)
        self.now = .05
        self.send(ZERO)
        self.now = .10
        with self.assertRaisesRegex(RuntimeError, 'restart'):
            self.send(LEFT)
        self.assert_stopped()

    def test_watchdog_brakes_during_blocked_write_and_fences_late_completion(self):
        watch = self.begin(threaded=True)
        stopped = threading.Event()
        self.motors.stop.side_effect = stopped.set
        def blocked(*pair):
            self.now = .16
            self.assertTrue(stopped.wait(1.), 'watchdog blocked behind motor or link lock')
        self.motors.set.side_effect = blocked
        with self.assertRaisesRegex(RuntimeError, 'dispatch gap'):
            self.send(FORWARD)
        self.assertGreaterEqual(self.motors.stop.call_count, 2)
        watch.close()
        self.assertFalse(watch.watch.is_alive())
        self.assert_stopped()

    def test_watchdog_brakes_without_controller_polling_or_camera_ticks(self):
        for disconnect in (True, False):
            watch = self.begin(threaded=True)
            if disconnect:
                self.link.disconnect_pending.return_value = True
            else:
                self.now = .15
            self.assertTrue(watch.done.wait(1.))
            watch.watch.join(.5)
            self.assert_stopped()

    def test_device_source_is_python36(self):
        ast.parse(Path(module.__file__).read_text(encoding='utf8'), feature_version=(3,6))


if __name__ == '__main__':
    unittest.main()
