"""Exercise the real v3 order book and controller with no motor or camera I/O."""
import json
import os
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from agv import explore
from agv.link import FakeLink, LinkController
from agv.link.mqtt import MqttLink
from agv.nav import NavMap, Navigator
from agv.tests.test_link_disconnect_fence import Runner

MAP = os.path.join(os.path.dirname(__file__), '..', '..', 'maps', 'mat_ssafy_v3.json')


class Link(FakeLink):
    hold_ready = True

    def __init__(self):
        super().__init__('physical-1')
        self.holds = []

    def publish_observation(self, msg):
        return True

    def poll_route_holds(self):
        out, self.holds = self.holds, []
        return out


class Arm:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.returning = threading.Event()
        self.home = threading.Event()
        self.home.set()
        self.moves = []
        self.feedback = True

    @contextmanager
    def connect(self):
        yield self

    def check_start(self):
        return True

    def supports(self, shelf, slot):
        return (shelf, slot) == ('N02', 3)

    def matches_layout(self, slots, shelf):
        return slots.binding(shelf)['slot_ids'] == [5, 6, 7, 8]

    def move(self, shelf, slot, permitted, on_ready):
        if not permitted():
            raise RuntimeError('interrupted')
        self.moves.append((shelf, slot))
        self.started.set()
        if not self.release.wait(2) or not permitted():
            return False
        on_ready()
        self.returning.set()
        return self.home.wait(2) and permitted() and self.feedback


class PrepareTests(unittest.TestCase):
    def setUp(self):
        self.link, self.arm, self.runner = Link(), Arm(), Runner()
        self.runner._sent = (0., 0.)
        self.addCleanup(self.arm.release.set)
        self.addCleanup(self.arm.home.set)
        m = NavMap.load(MAP)
        self.nav = Navigator(m, start='N02', hold_at_end=True)
        self.ctl = LinkController(self.link, self.nav, m.raw, start_node='N02', slot_driver=self.arm)
        self.ctl.attach(self.runner)
        self.action = dict(type='prepare_pick', shelf='N02', slot=3, robot_session=self.ctl.session)
        self.order = dict(order_id='order-1', seq=1, map_id=self.ctl.book.map_ref,
                          nodes=['N02', 'D02'], released_until='D02', action_at_end=self.action)

    def send(self):
        self.link.send(self.order)
        return self.ctl.step()

    def arrive(self, lost=False, short=False):
        self.nav.spur = dict(node='D02', state='entering', parent='N02')
        result = self.nav.spur_arrived()
        self.runner.state = 'park'
        self.runner._end_lost = lost
        self.runner._park = dict(target=120., res=result)
        self.ctl.step()
        self.runner._park = None
        self.runner._parked = dict(j=40., side='left')
        self.runner.odo = 90. if short else 120.
        self.runner.hold('nav_hold')
        return self.ctl.step()

    def test_line_loss_is_not_a_qualifying_stop(self):
        self.send()
        self.assertEqual('ERROR', self.arrive(lost=True)['status'])
        self.assertFalse(self.arm.moves or self.link.events)

    def test_reordered_slots_after_connection_block_route(self):
        self.nav.m.raw['shelf_ids'] = {'N0%d' % k: list(range(4*k-3, 4*k+1)) for k in range(1, 7)}
        self.nav.m.raw['shelf_ids']['N02'] = [5, 6, 8, 7]
        result = self.send()
        self.assertIsNotNone(result['rejected'])
        self.assertIsNone(self.ctl.book.current)
        self.assertFalse(self.arm.moves or self.link.events)

    def test_parking_timeout_short_of_target_blocks_preparation(self):
        self.send()
        self.assertEqual('ERROR', self.arrive(short=True)['status'])
        self.assertFalse(self.arm.moves or self.link.events)

    def finish(self):
        self.arm.release.set()
        for _ in range(100):
            state = self.ctl.step()
            if state['status'] != 'WORKING':
                return state
            time.sleep(.005)
        self.fail('slot command did not finish')

    def test_only_after_confirmed_stop_then_replay_is_idempotent(self):
        self.assertEqual('MOVING', self.send()['status'])
        self.assertIsNone(self.ctl.rejected)
        self.assertIsNotNone(self.runner.route_observations)
        self.assertFalse(self.arm.moves)
        self.assertEqual('WORKING', self.arrive()['status'])
        self.ctl.step()
        self.assertTrue(self.arm.started.wait(.5))
        self.assertEqual('WORKING', self.send()['status'])
        result = self.finish()
        self.assertEqual('IDLE', result['status'])
        self.assertEqual(dict(action='prepare_pick', shelf='N02', slot=3, phase='drive_ready'), result['task'])
        self.assertIsNone(result['carrying'])
        self.assertEqual('D02', result['last_node'])
        self.assertEqual('drive_ready', self.send()['task']['phase'])
        self.assertEqual(1, len(self.link.events))
        self.assertEqual([('N02', 3)], self.arm.moves)
        self.assertFalse(self.link.tasks or self.link.shelves)

    def test_waits_for_home_before_completing_or_releasing_next_order(self):
        self.arm.home.clear()
        self.send()
        self.arrive()
        self.arm.release.set()
        self.assertTrue(self.arm.returning.wait(.5))
        state = self.ctl.step()
        self.assertEqual('WORKING', state['status'])
        self.assertEqual('returning', state['task']['phase'])
        self.assertFalse(self.ctl.book.finished)
        self.arm.home.set()
        self.assertEqual('drive_ready', self.finish()['task']['phase'])
        self.assertTrue(self.ctl.book.finished)
        self.assertEqual({'observe': False, 'pick_place': False}, state['task_capabilities'])

    def test_unverified_return_blocks_next_order(self):
        self.arm.feedback = False
        self.send()
        self.arrive()
        self.finish()
        self.link.send(dict(self.order, order_id='next', action_at_end={'type':'none'}))
        state = self.ctl.step()
        self.assertIsNotNone(state['rejected'])
        self.assertEqual('ERROR', state['status'])
        self.assertEqual(1, self.runner.resume_count)

    def test_no_stop_subscription_no_departure(self):
        self.link.hold_ready = False
        self.assertIsNotNone(self.send()['rejected'])
        self.assertEqual(0, self.runner.resume_count)

    def test_slot_mode_rejects_other_actions_regardless_of_robot_name(self):
        self.link.robot_id = 'aisle-cart'
        for action in (dict(type='load', shelf='N02', slot=1),
                       dict(type='none', slot=1), dict(type='custom-action')):
            self.link.send(dict(self.order, action_at_end=action))
            self.assertIsNotNone(self.ctl.step()['rejected'])
        self.assertEqual(0, self.runner.resume_count)

    def test_lost_controller_during_idle_prevents_departure(self):
        self.arm.check_start = lambda: False
        state = self.send()
        self.assertEqual('ERROR', state['status'])
        self.assertIsNotNone(state['rejected'])
        self.assertIsNone(self.ctl.book.current)
        self.assertEqual(0, self.runner.resume_count)

    def test_missing_ready_callback_is_not_completion(self):
        self.arm.move = lambda *args: True
        self.send()
        self.arrive()
        self.assertEqual('pose_failed', self.finish()['task']['phase'])

    def test_invalid_pose_orders_cannot_start_route(self):
        for bad in [dict(slot=True), dict(slot=3.0), dict(slot=0), dict(slot=5), dict(slot=2),
                    dict(shelf='N01'), dict(robot_session='old'), dict(servo=388)]:
            self.link.send(dict(self.order, action_at_end=dict(self.action, **bad)))
            self.assertIsNotNone(self.ctl.step()['rejected'])
        self.ctl.slot_driver = None
        self.assertIsNotNone(self.send()['rejected'])
        self.assertEqual(0, self.runner.resume_count)

    def test_unconfirmed_stop_never_moves_arm(self):
        self.assertEqual('MOVING', self.send()['status'])
        self.runner._sent = (.1, 0.)
        self.arrive()
        self.assertFalse(self.arm.moves)
        self.assertFalse(self.link.events)
        self.assertNotEqual('IDLE', self.ctl.step()['status'])

    def test_conflicting_slot_in_same_order_blocks_arming(self):
        self.send()
        self.link.send(dict(self.order, action_at_end=dict(self.action, slot=4)))
        self.assertEqual('ERROR', self.arrive()['status'])
        self.assertFalse(self.arm.moves)
        self.assertFalse(self.link.events)

    def test_only_the_exact_parked_spur_confirms_stop(self):
        self.send()
        self.nav.at_node = 'D02'
        self.nav.spur = dict(node='D01', state='parked', parent='N01')
        self.runner.hold('nav_hold')
        self.assertEqual('ERROR', self.ctl.step()['status'])
        self.assertFalse(self.link.events)
        self.assertFalse(self.arm.moves)

    def test_event_delivery_failure_blocks_pose(self):
        self.link.publish_event = lambda event: False
        self.send()
        self.assertEqual('ERROR', self.arrive()['status'])
        self.assertFalse(self.arm.moves)
        self.ctl.step()
        self.assertIsNone(self.ctl.preparation)

    def test_broker_hold_prevents_writes_between_frames(self):
        link = MqttLink('physical-1')
        link.connected = link.hold_ready = True
        link._hold_enabled = True
        self.send()
        self.arrive()
        self.assertTrue(self.arm.started.wait(.5))
        self.ctl.link = link
        hold = dict(robot_session=self.ctl.session, map_id=self.ctl.book.map_ref,
                    order_id='order-1', seq=1)
        link._on_message(None, None, SimpleNamespace(topic=link.topic('hold'), qos=1,
                         retain=False, payload=json.dumps(hold).encode()))
        self.assertFalse(self.ctl.preparation._live())
        self.ctl.link = self.link

    def test_stop_during_pose_is_terminal(self):
        self.send()
        self.arrive()
        self.ctl.step()
        self.assertTrue(self.arm.started.wait(.5))
        self.link.holds.append(dict(robot_session=self.ctl.session, map_id=self.ctl.book.map_ref,
                                    order_id='order-1', seq=1))
        self.ctl.step()
        self.assertEqual('pose_failed', self.finish()['task']['phase'])
        self.assertEqual('ERROR', self.send()['status'])
        self.assertEqual(1, len(self.arm.moves))

    def test_link_loss_cancels_pose(self):
        self.send()
        self.arrive()
        self.ctl.step()
        self.assertTrue(self.arm.started.wait(.5))
        self.link.connected, self.link.disconnected_at = False, time.time()
        self.ctl.step()
        self.link.connected = True
        self.assertEqual('pose_failed', self.finish()['task']['phase'])

    def test_bad_feedback_fails_and_latches(self):
        self.arm.feedback = False
        self.send()
        self.arrive()
        state = self.finish()
        self.assertEqual('ERROR', state['status'])
        self.assertEqual('pose_failed', state['task']['phase'])
        self.assertIsNone(state['carrying'])
        self.assertTrue(state['error'])
        self.send()
        self.assertEqual(1, len(self.arm.moves))


class EntryTests(unittest.TestCase):
    args = ['--mode', 'serve', '--start', 'D07', '--map', MAP, '--robot', 'physical-1',
            '--enable-motors', '--slot-poses', 'poses.json']

    def test_invalid_combinations_and_missing_profile_before_hardware(self):
        with patch.object(explore, 'open_camera', side_effect=AssertionError), \
                patch('agv.arm.apply_saved', side_effect=AssertionError):
            for extra in (['--tasks'], ['--no-arm'], ['--camera', 'video:x'], []):
                self.assertEqual(2, explore.main(self.args + extra))

    def test_rejects_a_second_arm_owner_before_hardware(self):
        with patch.object(explore, 'open_camera', side_effect=AssertionError):
            self.assertEqual(2, explore.main(self.args, task_controller=object()))

    def test_failed_preflight_never_starts_other_hardware_or_mqtt(self):
        with patch.object(explore, 'open_camera') as camera, patch.object(explore, 'make_motors') as motors, \
                patch('agv.link.MqttLink') as mqtt, patch('agv.arm.apply_saved') as home, \
                patch('agv.task.slot_pose.load_profile') as profile:
            profile.return_value.connect.side_effect = RuntimeError('busy')
            self.assertEqual(1, explore.main(self.args))
            for method in (camera, motors, mqtt, home):
                method.assert_not_called()

    def test_cli_wires_profile_without_startup_servo_writes(self):
        arm = Arm()
        link = Link()
        link.wait_connected = lambda seconds: True
        with tempfile.TemporaryDirectory() as out, patch.object(explore, 'open_camera'), \
                patch.object(explore, 'make_motors'), patch.object(explore, 'ExploreRunner') as make_runner, \
                patch('agv.arm.apply_saved', side_effect=AssertionError), \
                patch('agv.link.MqttLink', return_value=link), \
                patch('agv.task.slot_pose.load_profile', return_value=arm), \
                patch('agv.link.LinkController', wraps=LinkController) as create:
            make_runner.return_value.finished = True
            make_runner.return_value.odo = 0
            make_runner.return_value.finish_reason = 'end'
            self.assertEqual(0, explore.main(self.args + ['--out', out]))
            self.assertIs(create.call_args[1]['slot_driver'], arm)
            self.assertFalse(arm.moves)
