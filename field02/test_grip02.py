"""Memory-only SC packet and servo telemetry fixtures, no device or launcher."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from field02 import grip02


class MemoryServo:
    def __init__(self):
        self.packet = SimpleNamespace(write1ByteTxRx=self.enable)
        self.port = object()
        self.recovery_required = False
        self.rows = {
            i: dict(position=n, goal=495 if i == 1 else n, torque=int(i == 1),
                    speed=60 if i == 1 else 0, moving=0, voltage=64, drive=0, fault=0)
            for i, n in enumerate((497, 474, 484, 651, 627), 1)}
        self.writes = []
        self.owned = True
        self.live = True
        self.after_write = lambda addr, value: None

    def verify_codec(self):
        return {'ok': True}

    def read_axis(self, axis, clock, deadline):
        return dict(self.rows[axis])

    def enable(self, port, axis, address, value):
        if port is not self.port or (axis, address, value) != (4, 40, 1):
            raise AssertionError('unexpected torque write')
        self.writes.append((axis, address, value))
        self.rows[axis]['torque'] = value
        self.after_write(address, value)
        return 0, 0

    def write_word(self, axis, address, value, clock, deadline):
        if axis != 4 or address not in (42, 46):
            raise AssertionError('wrong axis or register')
        self.writes.append((axis, address, value))
        if address == 42:
            self.rows[axis].update(goal=value, position=value)
        else:
            self.rows[axis]['speed'] = value
        self.after_write(address, value)


class EmptyGripTest(unittest.TestCase):
    def setUp(self):
        self.now = 100.
        self.enterContext(patch.object(grip02, 'time', SimpleNamespace(
            monotonic=lambda: self.now, sleep=self.sleep)))
        self.approved = dict.fromkeys(grip02.GRIP_CONFIRMATIONS, True)
        self.approved['robot'] = 'physical-2'

    def sleep(self, delay):
        self.now += delay

    def run_once(self, sdk, **changes):
        return grip02.empty_grip_test(sdk, lambda: sdk.owned,
                                      consent=dict(self.approved, **changes),
                                      permitted=lambda: sdk.live)

    def test_one_cycle_no_other_actuator_and_no_reuse(self):
        sdk = MemoryServo()
        result = self.run_once(sdk)
        self.assertEqual(result['status'], 'encoder_returned')
        self.assertFalse(result['grasp_verified'] or result['physical_stop_verified'])
        self.assertEqual(result['samples'][-1]['position'], 651)
        self.assertEqual(sdk.writes, [(4, 46, 20), (4, 40, 1)] +
                         [(4, 42, n) for n in (641, 631, 621, 631, 641, 651)])
        self.assertEqual(self.run_once(sdk)['status'], 'blocked')
        self.assertEqual(len(sdk.writes), 8)

    def test_no_implicit_approval_or_unverified_context(self):
        sdk = MemoryServo()
        self.assertEqual(grip02.empty_grip_test(sdk, lambda: True)['status'], 'blocked')
        for name in grip02.GRIP_CONFIRMATIONS:
            with self.subTest(name=name):
                self.assertEqual(self.run_once(sdk, **{name: 1})['status'], 'blocked')
        self.assertEqual(self.run_once(sdk, robot='physical-1')['status'], 'blocked')
        self.assertEqual(self.run_once(sdk, exclusive_bus=False)['status'], 'blocked')
        for attr in ('owned', 'live'):
            with patch.object(sdk, attr, False):
                self.assertEqual(self.run_once(sdk)['status'], 'blocked')
        with patch.object(sdk, 'recovery_required', True):
            self.assertEqual(self.run_once(sdk)['status'], 'blocked')
        self.assertEqual(sdk.writes, [])

    def test_wrong_start_or_electrical_fault_cannot_write(self):
        sdk = MemoryServo()
        for axis, key, value in ((1, 'goal', 497), (1, 'torque', 0), (1, 'position', 491),
                                 (2, 'position', 475), (2, 'voltage', 55), (3, 'drive', 300),
                                 (3, 'fault', 1), (4, 'goal', 650), (4, 'position', 652),
                                 (4, 'speed', 50), (4, 'torque', 1), (5, 'moving', 1)):
            with self.subTest(axis=axis, key=key), patch.dict(sdk.rows[axis], {key: value}):
                self.assertEqual(self.run_once(sdk)['status'], 'blocked')
                self.assertEqual(sdk.writes, [])

    def test_no_motion_on_speed_or_enable_uncertainty(self):
        for address in (46, 40):
            sdk = MemoryServo()
            def disrupt(addr, value):
                if addr == address:
                    raise OSError('unconfirmed')
            sdk.after_write = disrupt
            result = self.run_once(sdk)
            self.assertEqual(result['status'], 'unconfirmed')
            self.assertFalse(result['motion_attempted'])
            self.assertEqual(sdk.writes[-1][1], address)
            self.assertTrue(sdk.recovery_required)

    def test_operator_interrupt_does_not_trigger_reopen(self):
        sdk = MemoryServo()
        def interrupt(addr, value):
            if (addr, value) == (42, 621):
                sdk.rows[4]['position'] = 626
                raise KeyboardInterrupt()
        sdk.after_write = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_once(sdk)
        self.assertEqual(sdk.writes[2:], [(4, 42, n) for n in (641, 631, 621, 626)])
        self.assertTrue(sdk.recovery_required)

    def test_displacement_during_stroke_cancels_and_holds_at_feedback(self):
        for axis in (1, 2, 3, 5):
            sdk = MemoryServo()
            def disturb(addr, value):
                if (addr, value) == (42, 641):
                    sdk.rows[axis]['position'] += 1
                    sdk.rows[4]['position'] = 646
            sdk.after_write = disturb
            result = self.run_once(sdk)
            self.assertEqual(result['status'], 'unconfirmed')
            self.assertEqual(result['hold'], 'goal_readback')
            self.assertEqual(sdk.writes[2:], [(4, 42, 641), (4, 42, 646)])
            self.assertTrue(sdk.recovery_required)

    def test_ambiguous_write_no_retry_or_opening(self):
        sdk = MemoryServo()
        def interrupt(addr, value):
            if (addr, value) == (42, 631):
                sdk.rows[4]['position'] = 637
                raise OSError('lost reply')
        sdk.after_write = interrupt
        result = self.run_once(sdk)
        self.assertEqual(result['status'], 'unconfirmed')
        self.assertEqual(result['hold'], 'goal_readback')
        self.assertEqual(sdk.writes[2:], [(4, 42, 641), (4, 42, 631), (4, 42, 637)])

    def test_loss_of_permission_or_stall_stops_further_travel(self):
        for kind in ('cancel', 'stall'):
            sdk = MemoryServo()
            def interrupt(addr, value):
                if (addr, value) == (42, 641):
                    sdk.rows[4].update(position=648, moving=1)
                    if kind == 'cancel':
                        sdk.live = False
            sdk.after_write = interrupt
            result = self.run_once(sdk)
            self.assertEqual(result['status'], 'unconfirmed')
            self.assertEqual(result['hold'], 'goal_readback')
            self.assertEqual(sdk.writes[2:], [(4, 42, 641), (4, 42, 648)])

    def test_changed_owner_fault_overshoot_or_speed_blocks_additional_writes(self):
        for kind in ('owner', 'goal', 'fault', 'voltage', 'drive', 'speed', 'position'):
            sdk = MemoryServo()
            def break_feedback(addr, value):
                if (addr, value) == (42, 641):
                    if kind == 'owner':
                        sdk.owned = False
                    else:
                        sdk.rows[4][kind] = dict(goal=638, fault=1, voltage=55, drive=301,
                                                 speed=50, position=620)[kind]
            sdk.after_write = break_feedback
            self.assertEqual(self.run_once(sdk)['status'], 'unconfirmed')
            self.assertEqual(sdk.writes[2:], [(4, 42, 641)])
