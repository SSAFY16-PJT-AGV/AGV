"""Persistent, supervised preparation cycles with no live MQTT or actuators."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from server.empty_trip import MAP
from server.field_station import FieldStation


class SlotOrders(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.station = s = FieldStation(self.path, '0123456789abcdef', choose=True)
        self.packets = []

        def publish(topic, payload, **kwargs):
            self.packets.append((topic, json.loads(payload)))
            return SimpleNamespace(rc=0)

        s.link = True
        s.client = SimpleNamespace(publish=publish)
        self.now = 100.
        clock = patch('server.field_station.time', wraps=time)
        clock.start().monotonic.return_value = self.now
        self.addCleanup(clock.stop)
        s.watchers[1] = self.now
        s.receive('conn', 'online', self.now)
        self.idle = dict(robot_session='abcdef0123456789', map_id=MAP, ts=1., order_id=None,
                         seq=None, released_until=None, status='IDLE', last_node='D07',
                         edge=None, next_node=None, error=None, rejected=None, task=None,
                         carrying=None, pose=dict(x=0., y=508., th=0., src='start'),
                         obs_id=0, hold_ready=True)
        s.receive('state', self.idle, self.now)

    def submit(self, command='준비 N02 3'):
        try:
            return self.station.submit(command)
        except ValueError as exc:
            self.fail('valid command rejected: %s (%s)' % (command, exc))

    def report(self, order, phase, ts):
        action = order['action_at_end']
        target = order['released_until']
        x, y = self.station.m.geom.nodes[target]
        task = dict(action='prepare_pick', shelf=action['shelf'], slot=action['slot'], phase=phase)
        status = {'drive_ready': 'IDLE', 'pose_failed': 'ERROR'}.get(phase, 'WORKING')
        return dict(self.idle, ts=ts, order_id=order['order_id'], seq=order['seq'],
                    released_until=target, last_node=target, task=task, status=status,
                    pose=dict(x=x, y=y, th=None, src='node'))

    def stop_event(self, order):
        event = dict(robot_session=self.idle['robot_session'], map_id=MAP, type='rear_clear',
                     stopped_at=order['released_until'], event_id=order['order_id'] + '-end',
                     order_id=order['order_id'], seq=order['seq'])
        self.station.receive('event', event, self.now)

    def receive(self, state):
        self.station.receive('state', state, self.now)
        self.station.tick(self.now)

    def test_preparation_binds_local_slot_and_receiver(self):
        order = self.submit()
        self.assertEqual(order['nodes'][-2:], ['N02', 'D02'])
        self.assertEqual(order['released_until'], 'D02')
        self.assertEqual(order['action_at_end'], dict(
            type='prepare_pick', shelf='N02', slot=3, robot_session='abcdef0123456789'))
        self.assertEqual(self.packets, [(self.station.base+'order', order)])
        self.assertEqual(json.loads((self.path/'submitted.json').read_bytes()), order)

    def test_map_layout_controls_slot_count(self):
        # Exercise the synthetic layout separately from the exact-map guard.
        from mapping.patch_routes import PatchRoutes
        with patch.dict(self.station.m.map.raw, shelf_ids={'N02': [101, 102, 103, 104, 105]}), \
                patch('server.charge_trip.load_patch_routes', return_value=PatchRoutes()):
            for bad in ['준비 N02 0', '준비 N02 6', '준비 N01 2', '준비 N02 02',
                        '준비 N02 +3', '준비 N02 1.0', '준비 N02 1 extra', '준비 N07 1']:
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    self.station.submit(bad)
            self.assertFalse(self.packets)
            self.assertEqual(self.submit('준비 N02 5')['action_at_end']['slot'], 5)

    def test_ready_needs_event_and_previous_order_for_continuation(self):
        first = self.submit()
        ready = self.report(first, 'drive_ready', 1.1)
        self.receive(ready)
        self.assertNotEqual(self.station.m.phase, 'PARKED')
        suffix = ' ' + first['order_id']
        with self.assertRaises(ValueError):
            self.station.submit('준비 N01 1' + suffix)
        self.stop_event(first)
        self.station.tick(self.now)
        self.assertEqual(self.station.m.phase, 'PARKED')
        for command in ('준비 N01 1', '준비 N01 1 wrong', '이동 N03', '준비 N02 1'+suffix,
                        '이동 N02'+suffix):
            with self.subTest(command=command), self.assertRaises(ValueError):
                self.station.submit(command)
        self.assertEqual(len(self.packets), 1)

        second = self.submit('준비 N01 1' + suffix)
        self.assertNotEqual(second['order_id'], first['order_id'])
        self.assertEqual(second['nodes'][:2], ['D02', 'N02'])
        self.assertEqual(second['nodes'][-2:], ['N01', 'D01'])
        self.assertEqual(second['seq'], 1)
        self.assertEqual(second['action_at_end']['slot'], 1)
        # A periodic IDLE report may cross the new order before the AGV accepts it.
        self.receive(dict(ready, ts=1.11))
        self.assertEqual(self.station.m.phase, 'TO_D01')
        self.receive(dict(self.idle, ts=1.12, status='MOVING', order_id=second['order_id'], seq=1,
                          last_node='D02', released_until='D01', next_node='N02', pose=None))
        self.assertEqual(self.station.m.last_seq, 2)
        self.receive(self.report(second, 'drive_ready', 1.13))
        self.assertNotEqual(self.station.m.phase, 'PARKED')
        self.stop_event(second)
        self.station.tick(self.now)
        self.assertEqual(self.station.m.phase, 'PARKED')
        third = self.submit('이동 N03 ' + second['order_id'])
        self.assertEqual(third['nodes'][:2], ['D01', 'N01'])
        self.assertEqual(third['action_at_end'], {'type': 'none'})
        self.assertEqual([o for _, o in self.packets], [first, second, third])

    def test_intermediate_phases_cannot_unlock_next_trip(self):
        order = self.submit()
        self.stop_event(order)
        for stamp, phase in [(1.01, 'positioning'), (1.02, 'returning')]:
            self.receive(self.report(order, phase, stamp))
            self.assertEqual(self.station.m.phase, 'TO_D02')
            self.assertIsNone(self.station.m.waiting)
            with self.assertRaises(ValueError):
                self.station.submit('이동 N03 ' + order['order_id'])
        self.receive(self.report(order, 'drive_ready', 1.03))
        self.assertEqual(self.station.m.phase, 'PARKED')
        self.assertEqual(len(self.packets), 1)

    def test_preparation_can_follow_a_verified_ordinary_patch_stop(self):
        order = self.submit('이동 N01')
        scope = dict(robot_session=self.idle['robot_session'], map_id=MAP,
                     order_id=order['order_id'], seq=1, obs_id=1)
        self.station.receive('obs', dict(scope, type='patch', color='orange'), self.now)
        self.stop_event(order)
        stopped = dict(self.idle, **scope)
        stopped.update(ts=1.1, status='IDLE', released_until='N01', last_node='N01',
                       dir='fwd', pose=dict(x=466., y=148., th=None, src='node'))
        self.receive(stopped)
        self.assertEqual(self.station.m.phase, 'PARKED')
        second = self.submit('준비 N01 2 ' + order['order_id'])
        self.assertEqual(second['nodes'], ['N01', 'D01'])
        self.assertEqual(second['action_at_end']['slot'], 2)

    def test_mismatched_or_unverified_report_cannot_complete(self):
        order = self.submit()
        self.stop_event(order)
        ready = self.report(order, 'drive_ready', 1.1)
        for fields in [dict(task=None), dict(task=dict(ready['task'], slot=2)),
                       dict(task=dict(ready['task'], slot=3.0)), dict(status='WORKING'),
                       dict(hold_ready=False), dict(carrying='milk'), dict(obs_id=True),
                       dict(pose=self.idle['pose']), dict(last_node='N02'), dict(seq=True),
                       dict(robot_session='wrong'), dict(order_id='wrong')]:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.station.m.telemetry('state', dict(ready, **fields), self.now)
            self.assertIsNone(self.station.m.waiting)
        self.receive(dict(ready, task=None))
        self.assertEqual(self.station.m.phase, 'HOLDING')
        self.assertEqual(self.packets[-1][0], self.station.base+'hold')

    def test_regression_after_returning_requests_hold(self):
        order = self.submit()
        self.receive(self.report(order, 'returning', 1.02))
        self.receive(self.report(order, 'positioning', 1.03))
        self.assertEqual(self.station.m.phase, 'HOLDING')

    def test_operator_stop_blocks_delayed_success(self):
        order = self.submit()
        self.receive(self.report(order, 'returning', 1.01))
        self.station.operator_stop()
        self.stop_event(order)
        self.receive(self.report(order, 'drive_ready', 1.02))
        self.assertEqual(self.station.m.phase, 'HOLDING')
        self.assertEqual(self.packets[-1][0], self.station.base+'hold')

    def test_verified_stop_starts_separate_arm_deadline(self):
        order = self.submit()
        self.station.started = self.now - 88.
        self.stop_event(order)
        self.receive(self.report(order, 'returning', 1.01))
        self.station.watchers[1] = self.now + 62.
        self.station.tick(self.now + 62.)
        self.assertEqual(self.station.m.phase, 'TO_D02')
        self.station.watchers[1] = self.now + 66.
        self.station.tick(self.now + 66.)
        self.assertEqual(self.station.m.phase, 'HOLDING')
        self.assertEqual(self.packets[-1][0], self.station.base+'hold')

    def test_servo_failure_is_terminal(self):
        order = self.submit()
        self.stop_event(order)
        self.receive(dict(self.report(order, 'pose_failed', 1.02), error='pose_unconfirmed'))
        self.receive(self.report(order, 'drive_ready', 1.03))
        self.assertEqual(self.station.m.phase, 'FAILED')
        self.assertEqual(self.station.m.reason, 'pose_unconfirmed')
        with self.assertRaises(ValueError):
            self.station.submit('준비 N01 2 ' + order['order_id'])
        self.assertEqual(len(self.packets), 1)
