import json
import threading
import unittest
from pathlib import Path

from agv.task.carry_servo import CarryServoController
from agv.task.onboard_server_owner import OnboardServerOwner
from agv.task.onboard_arm_factory import make_onboard_arm

CONFIG = Path(__file__).resolve().parents[1] / 'config' / 'robots' / 'physical-1'


class Clock:
    def __init__(self): self.now = 10.0
    def __call__(self): return self.now
    def sleep(self, seconds): self.now += seconds


class Bus:
    recovery_required = False
    def __init__(self):
        self.rows = {i: dict(position=p, goal=p, speed=150, torque=1, fault=0,
                             moving=0, drive=0, voltage=64)
                     for i, p in enumerate((514, 570, 496, 497, 514), 1)}
        self.writes = []
    def read_axis(self, axis, clock, deadline): return dict(self.rows[axis])
    def write_word(self, axis, address, value, clock, deadline):
        self.writes.append((axis, address, value))
        if address == 46:
            self.rows[axis]['speed'] = value
        elif address == 42:
            self.rows[axis].update(goal=value, position=value)
        else: raise AssertionError('unexpected register')


class CarryServoTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.bus = Bus()
        self.stages, self.actions = [], []
        self.disallow = set()
        with (CONFIG / 'carry.json').open(encoding='utf8') as f: self.carry = json.load(f)
        with (CONFIG / 'arc_shelf.json').open(encoding='utf8') as f: self.shelves = json.load(f)
        self.cmd = dict(op='pick', shelf='N02', slot=1, item='egg')
        self.sample = {'latest_frame': lambda: {'received_at': self.clock(), 'frame': object()},
                       'cancelled': lambda: False}
        def evidence(stage, cmd, sample):
            self.stages.append(stage)
            return stage not in self.disallow
        def gripper(action, cmd, sample, live):
            self.assertTrue(live())
            self.actions.append(action)
            self.bus.write_word(4, 42, 389 if action == 'close' else 497, self.clock, self.clock()+1)
            return True
        self.controller = CarryServoController(self.bus, threading.Event(), self.carry,
            self.shelves, gripper, evidence, lambda cmd, sample: True, lambda: True,
            754, clock=self.clock, sleep=self.clock.sleep, route_allowed=lambda cmd: True,
            hold_permitted=lambda: True)
        self.controller.bind_task_permit(lambda: True)

    def test_pick_then_place_uses_shared_path_and_separate_gripper(self):
        self.assertEqual((True, None), self.controller.run_command(self.cmd, self.sample))
        self.assertEqual(['open', 'close'], self.actions)
        goals = [(i, v) for i, a, v in self.bus.writes if a == 42]
        self.assertEqual([(4,497),(5,758),(1,320),(2,395),(3,447),(4,389),
                          (3,496),(2,570),(1,514),(5,514)], goals)
        self.assertIn('lifted', self.stages)
        self.cmd['op'] = 'place'
        self.assertEqual((True, None), self.controller.run_command(self.cmd, self.sample))
        self.assertEqual(['open', 'close', 'open'], self.actions)
        self.assertLess(self.stages.index('supported'), self.stages.index('released'))

    def test_missing_visual_confirmation_cannot_report_success_or_continue(self):
        self.disallow.add('target')
        self.assertEqual((False, 'arm_state_unknown'), self.controller.run_command(self.cmd, self.sample))
        self.assertEqual(['open'], self.actions)
        previous = list(self.bus.writes)
        self.assertEqual((False, 'arm_state_unknown'), self.controller.run_command(self.cmd, self.sample))
        self.assertEqual(previous, self.bus.writes)

    def test_camera_below_clearance_stops_before_pan(self):
        original = self.bus.write_word
        def low_camera(axis, address, value, clock, deadline):
            original(axis, address, value, clock, deadline)
            if axis == 5 and address == 42 and value == 758:
                self.bus.rows[5]['position'] = 753
        self.bus.write_word = low_camera
        self.assertEqual((False, 'arm_state_unknown'), self.controller.run_command(self.cmd, self.sample))
        self.assertNotIn((1, 42, 320), self.bus.writes)
        self.assertEqual(['open'], self.actions)

    def test_unknown_shelf_does_not_issue_motion(self):
        self.cmd['shelf'] = 'N01'
        self.assertEqual((False, 'arm_state_unknown'), self.controller.run_command(self.cmd, self.sample))
        self.assertEqual([], self.bus.writes)

    def test_missing_item_calibration_is_rejected_before_arm_movement(self):
        class UnconfiguredGripper:
            def validate(self, cmd): return False
            def __call__(self, *args): raise AssertionError('must not move')
        self.controller.gripper = UnconfiguredGripper()
        self.assertEqual((False, 'calibration_required'),
                         self.controller.run_command(self.cmd, self.sample))
        self.assertEqual([], self.bus.writes)
        self.assertEqual([], self.stages)

    def test_task_permit_is_required_before_any_motion(self):
        self.controller.bind_task_permit(lambda: False)
        self.assertEqual((False, 'arm_state_unknown'),
                         self.controller.run_command(self.cmd, self.sample))
        self.assertEqual([], self.bus.writes)

    def test_unverified_slot_and_item_are_rejected_before_motion(self):
        self.controller.route_allowed = lambda cmd: False
        self.assertEqual((False, 'calibration_required'),
                         self.controller.run_command(self.cmd, self.sample))
        self.assertEqual([], self.bus.writes)

    def test_route_verification_binds_operation_item_slot_and_pose(self):
        from agv.task.onboard_server_entry import verified_route_checker
        from agv.task.carry_paths import plan
        route = plan(self.carry, self.shelves, 'N02', 1, 'to_grasp')
        record = {'op': 'pick', 'item': 'egg', 'shelf': 'N02', 'slot': 1,
                  'carry': route['start'], 'grasp': route['end']}
        allowed = verified_route_checker(self.carry, self.shelves, [record])
        self.assertTrue(allowed(self.cmd))
        self.assertFalse(allowed(dict(self.cmd, op='place')))
        self.assertFalse(allowed(dict(self.cmd, item='milk')))
        changed = dict(record, grasp=dict(record['grasp'], **{'1': 321}))
        with self.assertRaises(ValueError):
            verified_route_checker(self.carry, self.shelves, [changed])

    def test_servo_only_pick_and_place_need_no_camera_or_confirmation(self):
        from agv.task.carry_gripper import CarryGripper
        from agv.tests.test_carry_gripper import profiles
        original = self.bus.write_word
        def contact(axis, addr, value, clock, deadline):
            original(axis, addr, value, clock, deadline)
            if axis == 4 and addr == 42 and value == 389:
                self.bus.rows[4]['position'] = 402
        self.bus.write_word = contact
        grip = CarryGripper(self.bus, threading.Event(), lambda: True, profiles(),
                            self.clock, self.clock.sleep)
        grip.bind_hold_permit(lambda: True)
        controller = CarryServoController(self.bus, threading.Event(), self.carry, self.shelves,
            grip, None, None, lambda: True, 754, clock=self.clock, sleep=self.clock.sleep,
            route_allowed=lambda cmd: True, hold_permitted=lambda: True, servo_only=True)
        controller.bind_task_permit(lambda: True)
        self.assertFalse(controller.needs_task_frame)
        self.assertEqual({'method': 'servo_feedback', 'payload_confirmed': False}, controller.task_verification)
        self.assertEqual((True, None), controller.run_command(self.cmd, {}))
        goals = [(i, v) for i, a, v in self.bus.writes if a == 42]
        self.assertEqual([(4,497),(5,758),(1,320),(2,395),(3,447),(4,389),
                          (3,496),(2,570),(1,514),(5,514)], goals)
        self.cmd['op'] = 'place'
        self.assertEqual((True, None), controller.run_command(self.cmd, {}))

    def test_servo_only_does_not_continue_if_gripper_contact_is_lost(self):
        from agv.task.carry_gripper import CarryGripper
        from agv.tests.test_carry_gripper import profiles
        original = self.bus.write_word
        def lose_contact(axis, addr, value, clock, deadline):
            original(axis, addr, value, clock, deadline)
            if axis == 4 and addr == 42 and value == 389:
                self.bus.rows[4]['position'] = 402
            elif axis == 3 and addr == 42 and value == 496:
                self.bus.rows[4]['position'] = 410
        self.bus.write_word = lose_contact
        grip = CarryGripper(self.bus, threading.Event(), lambda: True, profiles(),
                            self.clock, self.clock.sleep)
        controller = CarryServoController(self.bus, threading.Event(), self.carry, self.shelves,
            grip, None, None, lambda: True, 754, clock=self.clock, sleep=self.clock.sleep,
            route_allowed=lambda cmd: True, hold_permitted=lambda: True, servo_only=True)
        controller.bind_task_permit(lambda: True)
        self.assertEqual((False, 'arm_state_unknown'), controller.run_command(self.cmd, {}))
        self.assertNotIn((1, 42, 514), self.bus.writes)

    def test_servo_only_arm_bridge_runs_without_camera_frames(self):
        from agv.task.grip import OnboardGrip
        calls = []
        bridge = OnboardGrip(lambda cmd, sample: (calls.append((cmd, sample)), (True, None))[1],
                             require_frame=False)
        self.assertEqual((True, None), bridge({'op': 'pick'}))
        self.assertEqual('pick', calls[0][0]['op'])
        self.assertIsNone(calls[0][1]['latest_frame']())

    def test_loss_of_payload_does_not_report_pick_success(self):
        self.controller.loaded_ok = lambda cmd, sample: False
        self.assertEqual((False, 'arm_state_unknown'), self.controller.run_command(self.cmd, self.sample))
        self.assertEqual(['open', 'close'], self.actions)
        self.assertNotIn('lifted', self.stages)
        self.assertNotIn((2, 42, 570), self.bus.writes)

    def test_unconfirmed_lift_stops_before_returning_base(self):
        self.disallow.add('lifted')
        self.assertEqual((False, 'arm_state_unknown'), self.controller.run_command(self.cmd, self.sample))
        self.assertIn((2, 42, 570), self.bus.writes)
        self.assertNotIn((1, 42, 514), self.bus.writes)

    def test_stop_attempts_owned_axis_hold_after_permit_is_withdrawn(self):
        allowed = [True]
        self.controller.permitted = lambda: allowed[0]
        write = self.bus.write_word
        def interrupted(axis, addr, value, clock, deadline):
            write(axis, addr, value, clock, deadline)
            if axis == 5 and addr == 42 and value == 758:
                allowed[0] = False
                self.bus.rows[5]['position'] = 700
        self.bus.write_word = interrupted
        self.assertEqual((False, 'arm_state_unknown'), self.controller.run_command(self.cmd, self.sample))
        self.assertIn((5, 42, 700), self.bus.writes)
        self.assertNotIn((1, 42, 320), self.bus.writes)

    def test_owner_advertises_direct_command_to_arm_factory(self):
        class Port:
            def close(self): pass
        owner = OnboardServerOwner(Port, lambda port, stop: self.controller)
        with owner:
            self.assertTrue(owner.direct_command)
            self.assertTrue(callable(make_onboard_arm(owner, owner.read_pose()).grip_fn))


if __name__ == '__main__':
    unittest.main()
