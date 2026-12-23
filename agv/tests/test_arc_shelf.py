"""Exercise the normal order and arm interfaces with an in-memory bus and camera."""
import os
import threading
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from agv import arm
from agv.link.task_msgs import decode_action
from agv.nav.navmap import NavMap
from agv.task import ShelfView, SlotView
from agv.task import onboard_server_entry as entry
from agv.task.onboard_arm_factory import make_onboard_arm
from agv.task.onboard_command_cycle import OnboardCommandCycle
from agv.tools import teach_shelf


def grasp(slot, pan, shelf='N02'):
    ticks = dict(zip('12345', [pan, 356, 499, 466, 758 + slot % 3]))
    return dict(shelf=shelf, slot=slot, action='grasp', ticks=ticks,
                captured_at_utc='test', span_ticks=dict.fromkeys(ticks, 0),
                torque=dict.fromkeys(ticks, 1),
                degrees={k: arm.raw_to_deg(v) for k, v in ticks.items()})


class Bus:
    recovery_required = False

    def verify_codec(self):
        return {'ok': True}

    def __init__(self):
        self.rows = {i: dict(position=p, goal=p, moving=0, torque=1, fault=0,
                             voltage=74, drive=30, speed=75)
                     for i, p in enumerate([360, 356, 499, 466, 759], 1)}
        self.writes = []
        self.after_write = lambda: None

    def read_axis(self, axis, clock, deadline):
        return dict(self.rows[axis])

    def write_word(self, axis, address, value, clock, deadline):
        assert address == 42
        self.writes.append((axis, value))
        self.rows[axis].update(goal=value, position=max(401, value) if axis == 4 else value)
        self.after_write()


class ArcTests(unittest.TestCase):
    def setUp(self):
        self.bus = Bus()
        self.stop = threading.Event()
        self.live = True
        self.now, self.seq = 0.0, 0
        self.records = [grasp(1, 333), grasp(1, 360), grasp(2, 484),
                        grasp(3, 604), grasp(4, 729), grasp(1, 375, 'N01')]
        self.profile = dict(robot='physical-1', measured=True, camera_pose='arc',
                            tolerance_mm=2, tolerance_deg=1, lift_q2=510,
                            bounds=dict(zip('12345', [[300, 760], [340, 550], [470, 535],
                                                      [380, 480], [500, 790]])),
                            grips={'milk': {'goal': 390, 'contact': [398, 405]}},
                            step_ticks=10, speeds=dict.fromkeys('12345', 75), place_at_grasp=True)
        self.evidence = {}
        history = patch.object(teach_shelf, 'history', return_value=self.records)
        self.history = history.start()
        self.addCleanup(history.stop)

    def advance(self, dt):
        self.now += dt

    def latest(self):
        self.advance(.02)
        self.seq += 1
        return dict(sequence=self.seq, received_at=self.now, frame=self.seq)

    def observe(self, sample, cmd):
        closed = self.bus.rows[4]['position'] <= 405
        raised = self.bus.rows[2]['position'] > 363
        held = closed and (raised or cmd['op'] == 'place')
        obs = dict(cmd, sequence=sample['sequence'], camera_pose='arc', depth_confirmed=True,
                   path_clear=True, aligned=True, supported=not raised, gripped=closed,
                   carrying='milk' if held else None, state='empty' if held else 'milk')
        obs.update(self.evidence)
        return obs

    def controller(self):
        from agv.task.arc_shelf import ArcShelfController
        return ArcShelfController(self.bus, self.stop, 'physical-1', self.profile,
                                  self.observe, clock=lambda: self.now, sleep=self.advance,
                                  permitted=lambda: self.live)

    def cycle(self):
        return OnboardCommandCycle(self.controller().run_stage, clock=lambda: self.now,
                                   sleep=self.advance)

    def run_cmd(self, cycle, slot, op='pick', **kwargs):
        cmd = dict(op=op, slot=slot, shelf='N02', slot_id=4 + slot, item='milk',
                   center_mm=[180, 112, 110], yaw_deg=3)
        cmd.update(kwargs)
        return cycle(cmd, dict(self.latest(), latest_frame=self.latest,
                               cancelled=lambda: getattr(self, 'cancelled', False)))

    def during_lift(self, update):
        """Only inject feedback after closing, never during the clearance move."""
        def after_write():
            axis, goal = self.bus.writes[-1]
            if axis == 2 and self.bus.rows[4]['goal'] == self.profile['grips']['milk']['goal']:
                update(goal)
        self.bus.after_write = after_write

    def test_pick_and_place_at_each_configured_increment(self):
        for step in range(1, 11):
            with self.subTest(step=step):
                self.profile['step_ticks'] = step
                self.bus = Bus()
                cycle = self.cycle()
                self.assertEqual((True, None), self.run_cmd(cycle, 1))
                self.assertEqual(('held', 'verify_lift'), (cycle.state, cycle.last_stage))
                lift = self.bus.writes[self.bus.writes.index((4, 390)) + 1:]
                self.assertEqual((2, self.profile['lift_q2']), lift[-1])
                previous = self.records[1]['ticks']['2']
                for axis, goal in lift:
                    self.assertEqual(2, axis)
                    self.assertTrue(0 < goal - previous <= step)
                    previous = goal
                self.assertEqual((True, None), self.run_cmd(cycle, 1, 'place', shelf='N01', slot_id=1))
                self.assertEqual('empty', cycle.state)

    def test_separation_may_first_be_observed_at_the_final_height(self):
        self.profile.update(step_ticks=3, lift_q2=482)
        def delayed(goal):
            supported = goal < self.profile['lift_q2']
            self.evidence.update(supported=supported, state='milk' if supported else 'empty',
                                 carrying=None if supported else 'milk')
        self.during_lift(delayed)
        cycle = self.cycle()
        self.assertEqual((True, None), self.run_cmd(cycle, 3))
        self.assertEqual((2, 482), self.bus.writes[-1])
        self.assertEqual('verify_lift', cycle.last_stage)

    def test_cannot_start_lift_with_contradictory_cargo(self):
        def early_cargo():
            if self.bus.writes[-1] == (4, 390):
                self.evidence.update(carrying='milk')
        self.bus.after_write = early_cargo
        cycle = self.cycle()
        self.assertEqual((False, 'arm_state_unknown'), self.run_cmd(cycle, 1))
        self.assertEqual('lift', cycle.last_stage)
        self.assertEqual((4, 390), self.bus.writes[-1])

    def test_lift_stops_on_first_unconfirmed_waypoint(self):
        for bad in (dict(gripped=False), dict(state='unknown'), dict(state='empty'),
                    dict(carrying='milk'), dict(carrying='juice'), dict(path_clear=False),
                    dict(depth_confirmed=False), dict(slot=2, slot_id=6), dict(sequence=0),
                    dict(supported=False)):
            with self.subTest(bad=bad):
                self.bus = Bus()
                self.evidence = {}
                self.profile['step_ticks'] = 2
                self.during_lift(lambda q: self.evidence.update(bad) if q == 360 else None)
                cycle = self.cycle()
                self.assertEqual((False, 'arm_state_unknown'), self.run_cmd(cycle, 1))
                self.assertEqual('lift', cycle.last_stage)
                self.assertEqual((2, 360), self.bus.writes[-1])

    def test_lift_rejects_reversal_or_support_after_separation(self):
        for bad in (dict(state='milk', carrying=None, supported=True), dict(supported=True)):
            with self.subTest(bad=bad):
                self.bus = Bus()
                self.evidence = {}
                self.during_lift(lambda q: self.evidence.update(bad) if q == 376 else None)
                cycle = self.cycle()
                self.assertEqual((False, 'arm_state_unknown'), self.run_cmd(cycle, 1))
                self.assertEqual((2, 376), self.bus.writes[-1])
                self.assertEqual('unknown', cycle.state)

    def test_lift_stops_on_cumulative_gripper_slip_even_if_camera_reports_held(self):
        def slip(goal):
            self.bus.rows[4]['position'] += 3
            self.evidence.update(gripped=True, carrying='milk', state='empty', supported=False)
        self.during_lift(slip)
        cycle = self.cycle()
        self.assertEqual((False, 'arm_state_unknown'), self.run_cmd(cycle, 1))
        self.assertEqual((2, 376), self.bus.writes[-1])
        self.assertEqual('lift', cycle.last_stage)

    def test_no_pick_success_on_bad_final_evidence(self):
        for bad in (dict(state='milk', carrying=None, supported=True), dict(gripped=False),
                    dict(state='unknown'), dict(carrying='juice'), dict(supported=True)):
            with self.subTest(bad=bad):
                self.evidence = {}
                self.bus = Bus()
                self.during_lift(lambda q: self.evidence.update(bad) if q == self.profile['lift_q2'] else None)
                cycle = self.cycle()
                self.assertEqual((False, 'arm_state_unknown'), self.run_cmd(cycle, 1))
                self.assertEqual('verify_lift', cycle.last_stage)
                self.assertEqual('unknown', cycle.state)
                self.assertEqual((2, 510), self.bus.writes[-1])

    def test_lift_needs_a_frame_after_the_last_servo_settles(self):
        latest = self.latest
        frozen = []
        def stop_camera(goal):
            if goal == self.profile['lift_q2']:
                frozen.append(latest())
        self.latest = lambda: dict(frozen[0]) if frozen else latest()
        self.during_lift(stop_camera)
        cycle = self.cycle()
        self.assertEqual((False, 'arm_state_unknown'), self.run_cmd(cycle, 1))
        self.assertEqual('verify_lift', cycle.last_stage)
        self.assertEqual((2, 510), self.bus.writes[-1])
        self.assertEqual('unknown', cycle.state)

    def test_final_hold_must_still_have_the_lift_goal(self):
        latest = self.latest
        def changed_goal():
            if self.bus.writes and self.bus.writes[-1] == (2, self.profile['lift_q2']) and \
                    self.bus.rows[4]['goal'] == self.profile['grips']['milk']['goal']:
                self.bus.rows[2]['goal'] -= 1
            return latest()
        self.latest = changed_goal
        cycle = self.cycle()
        self.assertEqual((False, 'arm_state_unknown'), self.run_cmd(cycle, 1))
        self.assertEqual('verify_lift', cycle.last_stage)
        self.assertEqual('unknown', cycle.state)

    def test_grip_must_survive_processing_of_each_lift_frame(self):
        observe = self.observe

        def lose_contact(sample, cmd):
            result = observe(sample, cmd)
            if result['carrying'] == 'milk' and self.bus.rows[2]['goal'] == at_goal:
                self.bus.rows[4]['position'] = self.profile['grips']['milk']['goal']
            return result

        self.observe = lose_contact
        for at_goal, stage in [(366, 'lift'), (self.profile['lift_q2'], 'verify_lift')]:
            with self.subTest(at_goal=at_goal):
                self.bus = Bus()
                cycle = self.cycle()
                self.assertEqual((False, 'arm_state_unknown'), self.run_cmd(cycle, 1))
                self.assertEqual(stage, cycle.last_stage)
                self.assertEqual('unknown', cycle.state)
                self.assertEqual((2, at_goal), self.bus.writes[-1])

    def test_same_cycle_selects_latest_measured_pose_for_each_slot(self):
        for slot, pan in enumerate([360, 484, 604, 729], 1):
            with self.subTest(slot=slot):
                self.bus = Bus()
                cycle = self.cycle()
                self.assertEqual((True, None), self.run_cmd(cycle, slot))
                self.assertEqual('held', cycle.state)
                self.assertEqual([pan, 510, 499, 401, 758 + slot % 3],
                                 [self.bus.rows[i]['position'] for i in range(1, 6)])
                writes = self.bus.writes
                self.assertLess(writes.index((2, 356)), writes.index((4, 390)))
                self.assertEqual((2, 510), writes[-1])
                if slot != 1:
                    self.assertLess(writes.index((2, 510)), writes.index((1, pan)))
                    self.assertLess(writes.index((1, pan)), writes.index((2, 356)))

    def test_place_uses_destination_and_waits_for_support_before_opening(self):
        cycle = self.cycle()
        self.assertTrue(self.run_cmd(cycle, 3)[0])
        self.bus.writes.clear()
        self.assertEqual((True, None), self.run_cmd(cycle, 1, 'place', shelf='N01', slot_id=1))
        self.assertEqual('empty', cycle.state)
        writes = self.bus.writes
        self.assertLess(writes.index((1, 375)), writes.index((2, 356)))
        self.assertLess(writes.index((2, 356)), writes.index((4, 466)))
        self.assertEqual((2, 510), writes[-1])

    def test_no_support_no_release(self):
        cycle = self.cycle()
        self.assertTrue(self.run_cmd(cycle, 1)[0])
        self.evidence['supported'] = False
        self.bus.writes.clear()
        self.assertFalse(self.run_cmd(cycle, 2, 'place')[0])
        self.assertFalse(any(i == 4 for i, _ in self.bus.writes))

    def test_no_motion_for_missing_pose_wrong_slot_id_unknown_item_or_stale_view(self):
        for overrides in [dict(shelf='N03', slot_id=9), dict(slot_id=6), dict(item='other')]:
            self.assertFalse(self.run_cmd(self.cycle(), 1, **overrides)[0])
        for bad in [dict(sequence=0), dict(slot=3), dict(path_clear=False),
                    dict(depth_confirmed=False), dict(carrying='milk')]:
            self.evidence = bad
            self.assertFalse(self.run_cmd(self.cycle(), 1)[0])
        self.assertFalse(self.bus.writes)

    def test_no_unmeasured_or_out_of_range_profile(self):
        for bad in [dict(robot='physical-2'), dict(measured=False), dict(lift_q2=600),
                    dict(step_ticks=True), dict(lift_q2=355)]:
            with self.subTest(bad=bad), patch.dict(self.profile, bad):
                with self.assertRaises(ValueError):
                    self.controller()
        self.assertFalse(self.bus.writes)

    def test_closed_ticks_are_not_evidence_that_the_model_lifted(self):
        self.evidence.update(carrying=None, state='milk', supported=True)
        cycle = self.cycle()
        self.assertEqual((False, 'arm_state_unknown'), self.run_cmd(cycle, 2))
        self.assertIn((4, 390), self.bus.writes)
        self.assertEqual('verify_lift', cycle.last_stage)
        self.assertEqual((2, 510), self.bus.writes[-1])
        self.assertEqual('unknown', cycle.state)
        prior = list(self.bus.writes)
        self.assertFalse(self.run_cmd(cycle, 2)[0])
        self.assertEqual(prior, self.bus.writes)

    def test_cancel_during_clearance_prevents_next_write(self):
        self.bus.after_write = lambda: setattr(self, 'cancelled', True)
        self.assertFalse(self.run_cmd(self.cycle(), 4)[0])
        self.assertEqual([(2, 366)], self.bus.writes)

    def test_camera_rotation_aborts_on_lost_permission(self):
        self.profile['camera_poses'] = [[512, 710]]
        self.bus.rows[2].update(position=510, goal=510)
        self.bus.after_write = lambda: setattr(self, 'live', False)
        with self.assertRaises(RuntimeError):
            self.controller().move_pose({'1': 0, '5': arm.raw_to_deg(710)})
        self.assertEqual([(1, 370)], self.bus.writes)

    def test_executor_timeout_also_cancels_threaded_camera_motion(self):
        self.profile['camera_poses'] = [[512, 710]]
        self.bus.rows[2].update(position=510, goal=510)
        driver = make_onboard_arm(self.controller(), {})
        self.bus.after_write = driver.cancel_pending
        driver.start(dict(op='observe', servo_angles={'1': 0, '5': arm.raw_to_deg(710)}))
        driver._th.join(1)
        self.assertEqual('arm_state_unknown', driver.poll()['reason'])
        self.assertEqual([(1, 370)], self.bus.writes)

    def test_unknown_hold_or_accumulated_shoulder_drift_prevents_rotation(self):
        self.bus.rows[1]['goal'] = 490
        self.assertFalse(self.run_cmd(self.cycle(), 4)[0])
        self.assertFalse(self.bus.writes)
        self.bus = Bus()
        def drift():
            if self.bus.writes[-1][0] == 1:
                self.bus.rows[2]['position'] -= 3
        self.bus.after_write = drift
        self.assertFalse(self.run_cmd(self.cycle(), 4)[0])
        self.assertEqual([370, 380], [p for i, p in self.bus.writes if i == 1])

    def test_wrong_speed_before_or_during_action_blocks_more_writes(self):
        self.bus.rows[1]['speed'] = 0
        self.assertFalse(self.run_cmd(self.cycle(), 2)[0])
        self.assertFalse(self.bus.writes)
        self.bus = Bus()
        self.bus.after_write = lambda: self.bus.rows[2].update(speed=1000)
        self.assertFalse(self.run_cmd(self.cycle(), 2)[0])
        self.assertEqual([(2, 366)], self.bus.writes)

    def test_stage_can_see_cancellation_after_first_frame(self):
        def stage(name, cmd, sample):
            if name == 'raise_clearance':
                self.cancelled = True
                self.saw_cancel = sample['cancelled']()
            return dict(status='observed')
        self.saw_cancel = False
        self.assertFalse(self.run_cmd(OnboardCommandCycle(stage), 3)[0])
        self.assertTrue(self.saw_cancel)

    def test_wrong_target_during_pan_prevents_descent(self):
        def move_target():
            if self.bus.writes[-1][0] == 1:
                self.evidence.update(slot=2, slot_id=6)
        self.bus.after_write = move_target
        self.assertFalse(self.run_cmd(self.cycle(), 3)[0])
        self.assertEqual((1, 370), self.bus.writes[-1])

    def test_fault_or_unconfirmed_goal_stops_ramp(self):
        for bad in [dict(fault=1), dict(goal=356), dict(position=356), dict(drive=305)]:
            self.bus = Bus()
            self.bus.after_write = lambda: self.bus.rows[2].update(bad)
            self.assertFalse(self.run_cmd(self.cycle(), 4)[0])
            self.assertEqual([(2, 366)], self.bus.writes)

    def test_no_descent_at_misaligned_destination(self):
        cycle = self.cycle()
        self.assertTrue(self.run_cmd(cycle, 3)[0])
        self.bus.writes.clear()
        self.evidence.update(aligned=False)
        self.assertFalse(self.run_cmd(cycle, 2, 'place')[0])
        self.assertFalse(any(i == 2 and p < 510 for i, p in self.bus.writes))

    def test_held_camera_move_only_at_clearance_and_to_commissioned_pose(self):
        self.profile['camera_poses'] = [[512, 710]]
        controller = self.controller()
        angles = {'1': 0, '5': arm.raw_to_deg(710)}
        with self.assertRaises(RuntimeError):
            controller.move_pose(angles)
        self.assertFalse(self.bus.writes)
        self.bus.rows[2].update(position=510, goal=510)
        with self.assertRaises(RuntimeError):
            controller.move_pose(dict(angles, **{'1': 10}))
        self.assertFalse(self.bus.writes)
        controller.move_pose(angles)
        self.assertEqual([512, 710], [self.bus.rows[i]['position'] for i in (1, 5)])
        self.assertTrue(all(i in (1, 5) for i, _ in self.bus.writes))

    def test_server_requires_explicit_enable_before_loading_sdk(self):
        with patch.object(teach_shelf, 'load_sdk') as load:
            with self.assertRaises(RuntimeError):
                entry.run_arc_server([], 'physical-1', self.profile, self.observe, lambda: True)
            load.assert_not_called()

    def test_server_order_through_task_executor_and_threaded_grip(self):
        from agv import explore
        from agv.task.arc_shelf import ArcShelfController
        self.profile['step_ticks'] = 5
        port = Mock()
        port.port.ser.fileno.return_value = 8
        self.profile['camera_poses'] = [[512, 710]]
        def server(argv, task_controller):
            self.assertIn('--tasks', argv)
            self.assertIn('serve', argv)
            tasks = explore._make_tasks(None, {}, 'physical-1', None, controller=task_controller)
            tasks.observe_angles = task_controller.read_pose()
            tasks.drive_angles = {'1': 0, '5': arm.raw_to_deg(710)}
            navmap = NavMap.load('maps/mat_ssafy_v3.json')
            task = decode_action(dict(type='pick', slot_id=7, product_type='milk'),
                                 ['N02', 'D02'], navmap, tasks.slot_of)
            self.assertEqual(('N02', 3), (task.shelf, task.slot))
            tasks._look = Mock(side_effect=[
                ShelfView('N02', True, {3: SlotView(3, state, marker, [180, 0, 110], 0)},
                          {'yaw_deg': 0}, None)
                for state, marker in [('milk', 30), ('empty', None)]])
            tasks.start(task, time.monotonic())
            image = np.zeros((20, 20, 3), dtype=np.uint8)
            end = time.monotonic() + 4
            while time.monotonic() < end:
                result = tasks.step(time.monotonic(), image)
                if result:
                    return result
                self.assertNotEqual('arm_state_unknown', tasks.phase)
                time.sleep(.002)
            self.fail('arm did not finish')

        def fast_controller(*args, **kw):
            return ArcShelfController(*args, sleep=lambda _: time.sleep(.001), **kw)

        with patch.object(teach_shelf, 'load_sdk'), \
                patch.object(entry, 'open_physical_port', return_value=port), \
                patch('agv.task.field_owner.port_holders',
                      side_effect=lambda _: [] if not entry.open_physical_port.called else
                      ['/proc/%d/fd/8' % os.getpid()]), \
                patch('agv.task.servo_init_controller.SDKAdapter', return_value=self.bus), \
                patch('agv.task.arc_shelf.ArcShelfController', side_effect=fast_controller), \
                patch.object(explore, 'main', side_effect=server):
            result = entry.run_arc_server([], 'physical-1', self.profile, self.observe,
                                          lambda: True, enabled=True)
        self.assertTrue(result.ok)
        self.assertEqual('milk', result.carrying)
        self.assertIn((1, 604), self.bus.writes)
        self.assertEqual(1, self.bus.writes.count((4, 390)))
        self.assertEqual((5, 710), self.bus.writes[-1])
        port.close.assert_called_once_with()
