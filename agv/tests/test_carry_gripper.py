import threading
import unittest

from agv.task.carry_gripper import CarryGripper, validate_profiles
from agv.tests.test_carry_servo import Bus, Clock


def profiles():
    return {'egg': {'verified': True, 'min_tick': 389, 'max_tick': 500,
                    'open_tick': 497, 'close_tick': 389,
                    'close_contact': [400, 405], 'speed': 30}}


class CarryGripperTest(unittest.TestCase):
    def setUp(self):
        self.bus, self.clock = Bus(), Clock()
        self.gripper = CarryGripper(self.bus, threading.Event(), lambda: True,
                                    profiles(), self.clock, self.clock.sleep)
        self.gripper.bind_hold_permit(lambda: True)
        self.cmd = {'op': 'pick', 'item': 'egg'}

    def test_unconfigured_and_invalid_profiles_are_rejected(self):
        self.assertFalse(self.gripper.validate({'op': 'pick', 'item': 'milk'}))
        with self.assertRaises(ValueError):
            self.gripper('close', {'op': 'pick', 'item': 'milk'}, {}, lambda: True)
        self.assertEqual([], self.bus.writes)
        data = profiles()
        data['egg']['verified'] = False
        with self.assertRaises(ValueError): validate_profiles(data)

    def test_close_accepts_only_commissioned_contact_range(self):
        write = self.bus.write_word
        def contact(axis, addr, value, clock, deadline):
            write(axis, addr, value, clock, deadline)
            if axis == 4 and addr == 42:
                self.bus.rows[4]['position'] = 402
        self.bus.write_word = contact
        self.assertTrue(self.gripper('close', self.cmd, {}, lambda: True))
        self.assertEqual([(4, 46, 30), (4, 42, 389)], self.bus.writes)

    def test_unexpected_stall_holds_and_fails(self):
        write = self.bus.write_word
        def stall(axis, addr, value, clock, deadline):
            write(axis, addr, value, clock, deadline)
            if axis == 4 and addr == 42 and value == 389:
                self.bus.rows[4]['position'] = 450
        self.bus.write_word = stall
        with self.assertRaisesRegex(RuntimeError, 'verified range'):
            self.gripper('close', self.cmd, {}, lambda: True)
        self.assertEqual((4, 42, 450), self.bus.writes[-1])

    def test_open_is_separate_and_needs_a_matching_place_command(self):
        self.assertTrue(self.gripper('open', self.cmd, {}, lambda: True))
        self.bus.writes[:] = []
        self.cmd['op'] = 'place'
        self.bus.rows[4].update(position=402, goal=389)
        self.assertTrue(self.gripper('open', self.cmd, {}, lambda: True))
        self.assertEqual([(4, 46, 30), (4, 42, 497)], self.bus.writes)

    def test_stale_or_faulted_passive_axis_prevents_motion(self):
        self.bus.rows[2]['fault'] = 1
        with self.assertRaisesRegex(RuntimeError, 'invalid servo feedback'):
            self.gripper('close', self.cmd, {}, lambda: True)
        self.assertEqual([], self.bus.writes)

    def test_withdrawn_permit_attempts_hold_when_bus_is_still_owned(self):
        allowed = [True]
        write = self.bus.write_word
        def interrupted(axis, addr, value, clock, deadline):
            write(axis, addr, value, clock, deadline)
            if addr == 42 and value == 389:
                allowed[0] = False
                self.bus.rows[4]['position'] = 450
        self.bus.write_word = interrupted
        with self.assertRaisesRegex(RuntimeError, 'permit withdrawn'):
            self.gripper('close', self.cmd, {}, lambda: allowed[0])
        self.assertEqual((4, 42, 450), self.bus.writes[-1])


if __name__ == '__main__':
    unittest.main()
