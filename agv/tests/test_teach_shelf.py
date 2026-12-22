"""Servo feedback only. No Jetson SDK, serial device, camera or motors."""
from contextlib import contextmanager, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agv.tools import teach_shelf as teach


class Feedback:
    recovery_required = False

    def __init__(self):
        self.rows = {i: dict(position=p, goal=512, torque=0, moving=0, fault=0,
                             voltage=74, drive=0, speed=75)
                     for i, p in enumerate([512, 749, 171, 466, 727], 1)}
        self.reads = []

    def read_axis(self, axis, clock, deadline):
        self.reads.append(axis)
        return dict(self.rows[axis])


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.sdk = Feedback()

    def capture(self, exclusive=lambda: True):
        with patch.object(teach.time, 'sleep', return_value=None):
            return teach.capture(self.sdk, exclusive)

    def test_measures_all_five_actual_positions_even_with_unpowered_stale_goals(self):
        pose = self.capture()
        self.assertEqual(self.sdk.reads, [1, 2, 3, 4, 5] * 3)
        self.assertEqual(pose['ticks'], {'1': 512, '2': 749, '3': 171, '4': 466, '5': 727})
        self.assertEqual(pose['degrees']['1'], 0.0)
        self.assertEqual(pose['degrees']['4'], -9.7)
        self.assertEqual(pose['torque']['4'], 0)
        self.assertTrue(pose['captured_at_utc'].endswith('Z'))

    def test_saves_median_and_span_for_small_jitter_but_rejects_accumulated_drift(self):
        for values in ([466, 468, 467], [466, 468, 469]):
            readings = iter(values)
            read = self.sdk.read_axis

            def read_jitter(axis, clock, deadline):
                row = read(axis, clock, deadline)
                if axis == 4:
                    row['position'] = next(readings)
                return row

            with patch.object(self.sdk, 'read_axis', read_jitter):
                if values[-1] == 467:
                    pose = self.capture()
                    self.assertEqual(pose['ticks']['4'], 467)
                    self.assertEqual(pose['span_ticks']['4'], 2)
                else:
                    with self.assertRaisesRegex(RuntimeError, '4번'):
                        self.capture()

    def test_rejects_invalid_or_moving_servo_and_communication_errors(self):
        for change in (dict(position=-1), dict(position=1024), dict(position=None),
                       dict(position=True), dict(fault=1), dict(moving=1), dict(torque=3)):
            with self.subTest(change=change), patch.dict(self.sdk.rows[3], change):
                with self.assertRaisesRegex(RuntimeError, '3번'):
                    self.capture()
        with patch.object(self.sdk, 'read_axis', side_effect=TimeoutError()):
            with self.assertRaises(TimeoutError):
                self.capture()

    def test_missing_ownership_or_latched_error_prevents_a_record(self):
        with self.assertRaises(RuntimeError):
            self.capture(lambda: len(self.sdk.reads) < 15)
        self.sdk.recovery_required = True
        with self.assertRaises(RuntimeError):
            self.capture()

    def test_unstable_torque_state_is_not_a_single_pose(self):
        def checked():
            if len(self.sdk.reads) >= 5:
                self.sdk.rows[1]['torque'] = 1
            return True
        with self.assertRaisesRegex(RuntimeError, '1번'):
            self.capture(checked)


class ShelfCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / 'physical-1'
        self.path = self.root / 'arc_shelf.json'
        dirs = patch.object(teach.robotcfg, 'ROBOTS_DIR', str(self.base))
        dirs.start()
        self.addCleanup(dirs.stop)
        sleep = patch.object(teach.time, 'sleep', return_value=None)
        sleep.start()
        self.addCleanup(sleep.stop)
        self.sdk = Feedback()


class HistoryTests(ShelfCase):
    def record(self, slot=1, action='grasp', shelf='N01', robot='physical-1'):
        pose = teach.capture(self.sdk, lambda: True)
        teach.append_pose(robot, shelf, slot, action, pose)

    def test_history_preserves_distinct_slots_actions_shelves_repeats_and_robots(self):
        self.root.mkdir()
        drive = self.root / 'explore.json'
        drive.write_bytes(b'untouched')
        self.record()
        self.record(2)
        self.record(action='lift')
        self.record(shelf='N02')
        self.sdk.rows[4]['position'] = 370
        self.record()
        self.record(robot='physical-2')
        data = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertEqual(data['robot'], 'physical-1')
        self.assertEqual([(p['shelf'], p['slot'], p['action'], p['ticks']['4'])
                          for p in data['records']],
                         [('N01', 1, 'grasp', 466), ('N01', 2, 'grasp', 466),
                          ('N01', 1, 'lift', 466), ('N02', 1, 'grasp', 466),
                          ('N01', 1, 'grasp', 370)])
        self.assertEqual(len(teach.history('physical-2')), 1)
        self.assertEqual(drive.read_bytes(), b'untouched')

    def test_rejects_corruption_or_wrong_robot_without_overwriting(self):
        self.record()
        good = json.loads(self.path.read_text(encoding='utf-8'))
        for content in ('{', '{}', json.dumps(dict(good, robot='physical-2')),
                        json.dumps(dict(good, records=[{}]))):
            self.path.write_text(content, encoding='utf-8')
            with self.assertRaises(ValueError):
                self.record()
            self.assertEqual(self.path.read_text(encoding='utf-8'), content)

    def test_invalid_location_or_action_is_never_written(self):
        for args in (dict(slot=5), dict(slot=0), dict(slot=True), dict(action='graspp'),
                     dict(shelf='N07'), dict(robot='../other')):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.record(**args)
        self.assertEqual(list(self.base.iterdir()), [])

    def test_failed_replacement_leaves_original_intact(self):
        self.record()
        old = self.path.read_bytes()
        with patch.object(teach.os, 'replace', side_effect=OSError('full')):
            with self.assertRaises(OSError):
                self.record(2)
        self.assertEqual(self.path.read_bytes(), old)
        self.assertEqual(list(self.root.iterdir()), [self.path])


class TerminalTests(ShelfCase):
    def run_tool(self, commands='', args=('--shelf', 'N01')):
        @contextmanager
        def bus():
            yield self.sdk, lambda: True

        output = StringIO()
        with patch.object(teach, 'read_bus', bus), patch('sys.stdin', StringIO(commands)), \
                redirect_stdout(output):
            status = teach.main(['--robot', 'physical-1'] + list(args))
        return status, output.getvalue()

    def test_preview_and_cancel_do_not_save_and_list_needs_no_device(self):
        status, preview = self.run_tool(args=['--read'])
        self.assertEqual(status, 0)
        self.assertIn('466', preview)
        self.assertIn('-9.7', preview)
        self.run_tool('1 grasp\nx\nq\n')
        self.assertFalse(self.path.exists())
        self.sdk.reads.clear()
        self.run_tool('0 grasp\n1 typo\nq\n')
        self.run_tool(args=['--list'])
        self.assertFalse(self.sdk.reads)

    def test_korean_and_english_commands_and_reopening_history(self):
        status, _ = self.run_tool('1 집기\n\n4 lift\n\nq\n')
        self.assertEqual(status, 0)
        self.assertEqual([(p['slot'], p['action']) for p in teach.history('physical-1')],
                         [(1, 'grasp'), (4, 'lift')])
        self.sdk.reads.clear()
        status, output = self.run_tool(args=['--list'])
        self.assertEqual(status, 0)
        for text in ('1칸', '집기', '4칸', '들기', 'N01', '466'):
            self.assertIn(text, output)
        self.assertFalse(self.sdk.reads)

    def test_failed_read_must_not_reuse_preview_or_leave_partial_record(self):
        self.sdk.rows[5]['moving'] = 1
        status, text = self.run_tool('r\n1 pan\n\nq\n')
        self.assertEqual(status, 0)
        self.assertIn('5번', text)
        self.assertFalse(self.path.exists())
        self.sdk.rows[5]['fault'] = 1
        status, _ = self.run_tool(args=['--read'])
        self.assertNotEqual(status, 0)

    def test_eof_during_confirmation_cancels_measurement(self):
        self.run_tool('2 approach\n')
        self.assertFalse(self.path.exists())

    def test_capture_rereads_after_live_view(self):
        stream = StringIO('2 pan\n\nq\n')
        stream.isatty = lambda: True

        def ready(*args):
            self.sdk.rows[1]['position'] = 580
            return [stream], [], []

        @contextmanager
        def bus():
            yield self.sdk, lambda: True

        with patch.object(teach, 'read_bus', bus), patch('sys.stdin', stream), \
                patch('select.select', ready), redirect_stdout(StringIO()):
            teach.main(['--robot', 'physical-1', '--shelf', 'N01'])
        self.assertEqual(teach.history('physical-1')[0]['ticks']['1'], 580)


class PortTests(unittest.TestCase):
    def test_busy_device_is_never_opened(self):
        with patch.object(teach, 'port_holders', return_value=['other']), \
                self.assertRaisesRegex(RuntimeError, '사용 중'):
            with teach.read_bus():
                self.fail('busy port')

    def test_actual_adapter_reads_only_and_releases_port_even_on_packet_error(self):
        # The SDK codec probe operates on a detached instance. Any real-port
        # write fails here, even if aimed at torque, speed or goal registers.
        class Packet:
            fail = False

            def read1ByteTxRx(self, port, axis, address):
                return ({40: 0, 65: 0, 66: 0, 62: 73}[address], 0, 0)

            def read2ByteTxRx(self, port, axis, address):
                data, code, error = self.readTxRx(port, axis, address, 2)
                return (data[0] * 256 + data[1], code, error)

            def readTxRx(self, port, axis, address, length):
                value = {56: 512 + axis, 42: 515, 46: 75, 60: 0}[address]
                return (divmod(value, 256), -1 if self.fail else 0, 0)

            def write2ByteTxRx(self, port, axis, address, value):
                return self.writeTxRx(port, axis, address, 2, divmod(value, 256))

            def writeTxRx(self, *args):
                raise AssertionError('physical servo write')

        packet = Packet()
        scs = SimpleNamespace(PacketHandler=lambda proto: packet)
        closed = []
        port = SimpleNamespace(port=SimpleNamespace(ser=SimpleNamespace(fileno=lambda: 7)),
                               close=lambda: closed.append(True))
        fd = '/proc/%d/fd/7' % teach.os.getpid()
        with patch.object(teach, 'load_sdk', return_value=scs), \
                patch.object(teach, 'open_physical_port', return_value=port), \
                patch.object(teach, 'port_holders', side_effect=[[], [fd], [fd], [fd], [], [fd], [fd]]):
            with teach.read_bus() as bus:
                self.assertEqual(teach.read_positions(*bus)[4]['position'], 516)
            packet.fail = True
            with self.assertRaises(teach.ServoCommunicationError):
                with teach.read_bus() as bus:
                    teach.read_positions(*bus)
        self.assertEqual(len(closed), 2)
