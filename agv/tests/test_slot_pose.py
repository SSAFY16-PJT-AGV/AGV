"""Measured preparation and return through the actual SC adapter, with no devices."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from agv.nav import NavMap
from agv.slot_map import SlotMap
from agv.tests.test_slot_map import warehouse
from agv.tools import teach_shelf


class FakeSC:
    """Mimic SC high-byte-first registers, including the adapter's detached codec probe."""

    def __init__(self):
        self.regs = {i: {40: 1, 42: p, 46: 70, 56: p, 60: 0, 62: 75, 65: 0, 66: 0}
                     for i, p in enumerate([510, 400, 501, 470, 530], 1)}
        self.reads = []
        self.writes = []
        self.on_write = lambda: None
        self.on_read = lambda: None
        self.write_result = (0, 0)
        self.read_result = (0, 0)

    def readTxRx(self, port, axis, address, length):
        self.reads.append((axis, address))
        self.on_read()
        return (list(self.regs[axis][address].to_bytes(length, 'big')),) + self.read_result

    def read1ByteTxRx(self, port, axis, address):
        data, code, error = self.readTxRx(port, axis, address, 1)
        return data[0], code, error

    def read2ByteTxRx(self, port, axis, address):
        data, code, error = self.readTxRx(port, axis, address, 2)
        return (data[0] * 256 + data[1], code, error)

    def write2ByteTxRx(self, port, axis, address, value):
        return self.writeTxRx(port, axis, address, 2, divmod(value, 256))

    def writeTxRx(self, port, axis, address, length, data):
        assert address == 42 and length == 2 and len(data) == 2
        assert axis in (1, 2, 3, 5)
        target = int.from_bytes(bytes(data), 'big')
        self.regs[axis].update({42: target, 56: target})
        self.writes.append((axis, target))
        self.on_write()
        return self.write_result


class TestLayout:
    map_ref = 'aisle@v6'

    def arc(self, shelf):
        return None

    def destination(self, shelf, slot):
        if (shelf, slot) not in [('upper', 8), ('upper', 3), ('short', 1)]:
            raise ValueError('unknown slot')
        return 'bay-' + shelf


class PoseCase(unittest.TestCase):
    def setUp(self):
        from agv.task import slot_pose
        self.slot_pose = slot_pose
        self.bus = FakeSC()
        self.layout = TestLayout()
        self.profile = dict(robot='physical-1', map_id=self.layout.map_ref,
                            measured=True, round_trip_verified=True, step_ticks=10,
                            start=dict(zip('12345', [510, 400, 501, 470, 530])),
                            bounds=dict.fromkeys('12345', [300, 700]),
                            speeds=dict.fromkeys('12345', 70),
                            ready={'upper': {'8': {'1': 524, '2': 412, '3': 491, '5': 531}}})
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.path = Path(self.stack.enter_context(tempfile.TemporaryDirectory())) / 'poses.json'
        self.now = 0.
        self.port = Mock(is_open=True)
        self.port.ser.fileno.return_value = 12
        self.sdk = Mock()
        self.sdk.PortHandler.return_value = self.port
        self.sdk.PacketHandler.return_value = self.bus
        self.locks, self.owners = [], []

        def ioctl(fd, op):
            self.locks.append((fd, op))
            self.owners = ['/proc/%d/fd/12' % os.getpid()] if op == 1 else []

        self.stack.enter_context(patch.dict('sys.modules', {
            'fcntl': SimpleNamespace(ioctl=ioctl),
            'termios': SimpleNamespace(TIOCEXCL=1, TIOCNXCL=2)}))
        self.stack.enter_context(patch.object(teach_shelf, 'load_sdk', return_value=self.sdk))
        self.stack.enter_context(patch.object(teach_shelf, 'port_holders', lambda device: self.owners))
        self.stack.enter_context(patch.object(slot_pose, 'monotonic', lambda: self.now))
        self.stack.enter_context(patch.object(slot_pose, 'sleep', self.sleep))

    def sleep(self, seconds):
        self.now += seconds

    def write(self, **fields):
        self.path.write_text(json.dumps(dict(self.profile, **fields)), encoding='utf8')

    def load(self, **fields):
        self.write(**fields)
        return self.slot_pose.load_profile(self.path, 'physical-1', self.layout)

    def connected(self, **fields):
        return self.stack.enter_context(self.load(**fields).connect())


class ArcPoseTests(PoseCase):
    def setUp(self):
        super().setUp()
        raw = warehouse()
        raw['shelf_ids']['rack-west'] = list(range(1, 11))
        self.map = NavMap(raw)
        arc = dict(front_radius_mm=350, target_radius_mm=380, height_mm=100, face_width_mm=30,
                   angles_deg=[44, 36, 25, 15, 5, 0, -15, -25, -36, -44], shelves=['rack-west'])
        self.config = dict(map_arcs={'warehouse@v7': [arc]})
        with patch('agv.slot_map._shared_layout', return_value=self.config):
            self.layout = SlotMap(self.map)
        self.bound = {'rack-west': self.layout.binding('rack-west')}
        self.pose = self.profile['ready']['upper']['8']
        self.profile.update(map_id=self.layout.map_ref, ready={'rack-west': {'8': self.pose}})

    def test_arc_profile_requires_explicit_layout_and_calibrated_direction(self):
        for fields in [{}, dict(layout=self.bound), dict(pan_increases_toward='right'),
                       dict(layout=self.bound, pan_increases_toward='up')]:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.load(**fields)
        driver = self.load(layout=self.bound, pan_increases_toward='right')
        self.assertTrue(driver.supports('rack-west', 8))
        self.assertFalse(driver.supports('rack-west', 3))

    def test_binding_rejects_changed_stop_ids_or_geometry_even_on_same_map(self):
        old = self.bound['rack-west']
        angles = old['arc']['angles_deg']
        ids = old['slot_ids']
        for change in [dict(stop='bay-X'), dict(slot_ids=[2, 1] + ids[2:]),
                       dict(slot_ids=[True] + ids[1:]), dict(slot_ids=[1.] + ids[1:]),
                       dict(arc=dict(old['arc'], height_mm=98)),
                       dict(arc=dict(old['arc'], angles_deg=[45] + angles[1:])),
                       dict(arc=dict(old['arc'], angles_deg=angles[:5] + [False] + angles[6:]))]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.load(layout={'rack-west': dict(old, **change)}, pan_increases_toward='right')

    def test_binding_covers_only_taught_arcs_and_cannot_survive_arc_removal(self):
        self.bound['rack-west']['arc']['front_radius_mm'] = 350
        self.profile['ready']['B'] = {'1': self.pose}
        driver = self.load(layout=self.bound, pan_increases_toward='right')
        self.assertTrue(driver.supports('B', 1))
        with self.assertRaises(ValueError):
            self.load(layout=dict(self.bound, B=self.layout.binding('B')), pan_increases_toward='right')
        self.layout = SlotMap(self.map)
        with self.assertRaises(ValueError):
            self.load(layout=self.bound, pan_increases_toward='right')

    def test_receiver_rechecks_arc_changes_before_another_order(self):
        driver = self.load(layout=self.bound, pan_increases_toward='right')
        self.assertTrue(driver.matches_layout(self.layout, 'rack-west'))
        self.assertFalse(driver.matches_layout(SlotMap(self.map), 'rack-west'))
        ids = self.map.raw['shelf_ids']
        swapped = {**ids, 'rack-west': [2, 1] + ids['rack-west'][2:]}
        with patch('agv.slot_map._shared_layout', return_value=self.config):
            self.assertFalse(driver.matches_layout(SlotMap(self.map, swapped), 'rack-west'))
            self.config['map_arcs']['warehouse@v7'][0]['angles_deg'][1] = 34
            self.assertFalse(driver.matches_layout(SlotMap(self.map), 'rack-west'))

    def test_new_arc_does_not_accept_a_running_straight_profile(self):
        curved = self.layout
        self.layout = SlotMap(self.map)
        driver = self.load()
        self.assertTrue(driver.matches_layout(self.layout, 'rack-west'))
        self.assertFalse(driver.matches_layout(curved, 'rack-west'))
        self.assertFalse(driver.matches_layout(self.layout, 'B'))
        other = NavMap(dict(self.map.raw, version=8))
        self.assertFalse(driver.matches_layout(SlotMap(other), 'rack-west'))

    def test_partial_arc_orders_pan_by_numeric_slot_and_never_infers_missing_targets(self):
        for side, third, last in [('right', 519, 540), ('left', 533, 519)]:
            with self.subTest(side=side):
                taught = {'10': {**self.pose, '1': last}, '8': self.pose, '3': {**self.pose, '1': third}}
                driver = self.load(layout=self.bound, pan_increases_toward=side, ready={'rack-west': taught})
                self.assertTrue(driver.supports('rack-west', 10))
                self.assertFalse(driver.supports('rack-west', 9))

    def test_partial_arc_blocks_duplicate_reversed_and_overlapping_pan_feedback(self):
        # The two-tick feedback bands overlap even at four ticks of separation.
        for side, last in [('right', 524), ('right', 510), ('right', 528),
                           ('left', 524), ('left', 530), ('left', 520)]:
            with self.subTest(side=side, last=last), self.assertRaises(ValueError):
                taught = {'10': {**self.pose, '1': last}, '8': self.pose}
                self.load(layout=self.bound, pan_increases_toward=side, ready={'rack-west': taught})


class SlotPoseTests(PoseCase):
    outward = [(2, 410), (2, 412), (1, 520), (1, 524), (3, 491), (5, 531)]
    inbound = [(5, 530), (3, 501), (1, 520), (1, 510), (2, 410), (2, 400)]

    def test_map_bound_path_is_retraced_exactly_in_one_session(self):
        driver = self.load()
        self.sdk.PortHandler.assert_not_called()
        self.assertTrue(driver.supports('upper', 8))
        for name, slot in [('upper', True), ('upper', 3), ('upper', 9), ('short', 8)]:
            self.assertFalse(driver.supports(name, slot))
        ready = []
        with driver.connect() as live:
            self.sdk.PortHandler.assert_called_once_with('/dev/ttyTHS1')
            self.port.setBaudRate.assert_called_once_with(1000000)
            self.sdk.PacketHandler.assert_called_once_with(1)
            self.assertEqual(self.locks, [(12, 1)])
            self.assertFalse(self.bus.writes)
            for _ in range(2):
                self.bus.writes.clear()
                self.assertIs(live.move('upper', 8, lambda: True,
                                        lambda: ready.append(self.bus.writes[:])), True)
                self.assertEqual(self.bus.writes, self.outward + self.inbound)
                self.assertEqual({str(i): row[56] for i, row in self.bus.regs.items()},
                                 self.profile['start'])
        self.assertEqual(ready, [self.outward, self.outward])
        self.assertEqual(self.locks, [(12, 1), (12, 2)])
        self.port.closePort.assert_called_once()
        with self.assertRaises(RuntimeError):
            live.move('upper', 8, lambda: True, lambda: None)

    def test_profile_refuses_unverified_reverse_path_other_map_and_undefined_slots(self):
        target = self.profile['ready']['upper']['8']
        for bad in [dict(measured=False), dict(robot='physical-2'), dict(step_ticks=True),
                    dict(step_ticks=11), dict(ready={}), dict(speeds={'1': 0}),
                    dict(round_trip_verified=False), dict(round_trip_verified=1),
                    dict(map_id='aisle@v7'), dict(ready={'short': {'8': target}}),
                    dict(ready={'upper': {'08': target}}), dict(ready={'upper': {'0': target}}),
                    dict(ready={'elsewhere': {'8': target}})]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.load(**bad)
        for key in ['round_trip_verified', 'map_id']:
            profile = dict(self.profile)
            del profile[key]
            self.path.write_text(json.dumps(profile), encoding='utf8')
            with self.assertRaises(ValueError):
                self.slot_pose.load_profile(self.path, 'physical-1', self.layout)
        for k, n in [('4', 441), ('2', 390), ('3', 712), ('5', 530.2)]:
            with self.assertRaises(ValueError):
                self.load(ready={'upper': {'8': dict(target, **{k: n})}})
        self.sdk.PortHandler.assert_not_called()

    def test_preflight_rejects_bad_feedback_and_releases_port(self):
        for addr, value in [(40, 0), (42, 471), (46, 0), (56, 511), (60, 330),
                            (62, 45), (65, 1), (66, 1)]:
            with self.subTest(address=addr), patch.dict(self.bus.regs[4], {addr: value}):
                with self.assertRaisesRegex(RuntimeError, 'axis 4'):
                    with self.load().connect():
                        self.fail('bad preflight')
                self.assertFalse(self.bus.writes)
                self.assertFalse(self.owners)

    def test_changed_gripper_status_while_driving_blocks_all_writes(self):
        driver = self.connected()
        self.bus.regs[4][65] = 1
        with self.assertRaisesRegex(RuntimeError, 'axis 4'):
            driver.move('upper', 8, lambda: True, lambda: None)
        self.assertFalse(self.bus.writes)

    def test_active_cycle_keeps_slot_eligible_but_rejects_concurrent_motion(self):
        driver = self.connected()
        def callback():
            self.assertTrue(driver.supports('upper', 8))
            with self.assertRaises(RuntimeError):
                driver.move('upper', 8, lambda: True, lambda: None)
        self.assertTrue(driver.move('upper', 8, lambda: True, callback))
        self.assertEqual(self.bus.writes, self.outward + self.inbound)

    def test_malformed_registers_do_not_pass_preflight(self):
        for address, value in [(40, True), (65, None), (62, float('nan'))]:
            with self.subTest(address=address), patch.object(
                    self.bus, 'read1ByteTxRx',
                    side_effect=lambda port, axis, addr: (
                        value if addr == address else self.bus.regs[axis][addr], 0, 0)):
                with self.assertRaises(RuntimeError):
                    with self.load().connect():
                        self.fail('bad register value')
                self.assertFalse(self.bus.writes)

    def test_external_port_owner_blocks_motion(self):
        driver = self.connected()
        self.owners.append('foreign')
        with self.assertRaises(RuntimeError):
            driver.move('upper', 8, lambda: True, lambda: None)
        self.assertFalse(self.bus.writes)

    def test_cancel_during_feedback_stops_before_next_read(self):
        driver = self.connected()
        self.bus.reads.clear()
        with self.assertRaises(RuntimeError):
            driver.move('upper', 8, lambda: len(self.bus.reads) < 3, lambda: None)
        self.assertEqual(len(self.bus.reads), 3)
        self.assertFalse(self.bus.writes)

    def test_stop_at_ready_does_not_start_return_or_allow_retry(self):
        driver = self.connected()
        ready = []
        with self.assertRaises(RuntimeError):
            driver.move('upper', 8, lambda: not ready, lambda: ready.append(True))
        self.assertEqual(ready, [True])
        with self.assertRaises(RuntimeError):
            driver.move('upper', 8, lambda: True, lambda: None)
        self.assertEqual(self.bus.writes, self.outward)

    def test_mid_return_fault_keeps_shoulder_elevated(self):
        driver = self.connected()
        def fault():
            if len(self.bus.writes) == len(self.outward) + 1:
                self.bus.regs[3][65] = 1
        self.bus.on_write = fault
        with self.assertRaisesRegex(RuntimeError, 'axis 3'):
            driver.move('upper', 8, lambda: True, lambda: None)
        self.assertEqual(self.bus.writes, self.outward + self.inbound[:1])
        self.assertEqual(self.bus.regs[2][56], 412)

    def test_missing_final_feedback_fails_even_if_all_goals_written(self):
        driver = self.connected()
        def fault():
            if self.bus.writes[-1] == (2, 400):
                self.bus.regs[2][56] = 410
        self.bus.on_write = fault
        with self.assertRaisesRegex(RuntimeError, 'axis 2'):
            driver.move('upper', 8, lambda: True, lambda: None)
        self.assertEqual(self.bus.writes, self.outward + self.inbound)

    def test_missing_ack_never_starts_a_recovery_movement(self):
        driver = self.connected()
        self.bus.write_result = (-1, 0)
        with self.assertRaises(RuntimeError):
            driver.move('upper', 8, lambda: True, lambda: None)
        self.assertEqual(self.bus.writes, self.outward[:1])

    def test_stalled_axis_stops_sequence(self):
        driver = self.connected()
        self.bus.on_write = lambda: self.bus.regs[2].update({66: 1})
        with self.assertRaises(RuntimeError):
            driver.move('upper', 8, lambda: True, lambda: None)
        self.assertEqual(self.bus.writes, self.outward[:1])

    def test_slow_read_blocks_remaining_IO(self):
        driver = self.connected()
        self.bus.reads.clear()
        self.bus.on_read = lambda: self.sleep(.6)
        with self.assertRaises(RuntimeError):
            driver.move('upper', 8, lambda: True, lambda: None)
        self.assertEqual(len(self.bus.reads), 1)
        self.assertFalse(self.bus.writes)

    def test_timeout_during_ready_callback_prevents_return(self):
        driver = self.connected()
        with self.assertRaises(RuntimeError):
            driver.move('upper', 8, lambda: True, lambda: self.sleep(60.))
        self.assertEqual(self.bus.writes, self.outward)
