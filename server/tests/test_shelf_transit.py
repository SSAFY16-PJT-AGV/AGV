"""Drive-only shelf orders through the real station parser, with a local packet sink."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from server.empty_trip import MAP
from server.field_station import FieldStation


class ShelfTransit(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.station = s = FieldStation(Path(folder.name), '0123456789abcdef', choose=True)
        self.packets = []

        def publish(topic, payload, **options):
            self.packets.append((topic, json.loads(payload), options))
            return SimpleNamespace(rc=0)

        self.now = 100.
        clock = patch('server.field_station.time', wraps=time)
        clock.start().monotonic.return_value = self.now
        self.addCleanup(clock.stop)
        s.link = True
        s.client = SimpleNamespace(publish=publish)
        s.watchers[1] = self.now
        s.receive('conn', 'online', self.now)
        self.idle = dict(robot_session='abcdef0123456789', map_id=MAP, ts=1., order_id=None,
                         seq=None, released_until=None, status='IDLE', last_node='D07',
                         edge=None, next_node=None, error=None, rejected=None, task=None,
                         carrying=None, pose=dict(x=0., y=508., th=0., src='start'),
                         obs_id=0, hold_ready=True)
        s.receive('state', self.idle, self.now)

    def drive(self, command, destination):
        order = self.station.submit(command)
        self.assertEqual(order['released_until'], destination)
        self.assertEqual(order['nodes'][-1], destination)
        self.assertEqual(order['action_at_end'], {'type': 'none'})
        self.assertEqual(self.packets[-1], (self.station.base+'order', order,
                                            dict(qos=1, retain=False)))
        return order

    def park(self, order, observations, direction):
        s = self.station
        target = order['released_until']
        scope = dict(robot_session=self.idle['robot_session'], map_id=MAP,
                     order_id=order['order_id'], seq=order['seq'])
        for number, obs in enumerate(observations, 1):
            s.receive('obs', dict(scope, obs_id=number, **obs), self.now)
        x, y = s.m.geom.nodes[target]
        stopped = dict(self.idle, **scope)
        stopped.update(ts=1.1, obs_id=len(observations), released_until=target,
                       last_node=target, dir=direction, pose=dict(x=x, y=y, th=None, src='node'))
        parent = s.m.map.spur_parent(target)
        if parent:
            px, py = s.m.geom.nodes[parent]
            entering = dict(stopped, ts=1.02, status='MOVING', last_node=parent, next_node=target,
                            pose=dict(x=px, y=py, th=None, src='spur'))
            s.receive('state', entering, self.now)
            # The receiver reports the endpoint while the chassis is still braking.
            s.receive('state', dict(stopped, ts=1.05, status='MOVING'), self.now)
            s.tick(self.now)
            self.assertIsNone(s.m.waiting)
            self.assertEqual(s.m.phase, 'TO_'+target)
        s.receive('state', stopped, self.now)
        s.tick(self.now)
        self.assertNotEqual(s.m.phase, 'PARKED')
        with self.assertRaises(ValueError):
            s.submit('이동 N03 ' + order['order_id'])
        s.receive('event', dict(scope, type='rear_clear', stopped_at=target,
                                event_id=order['order_id']+'-end'), self.now)
        s.tick(self.now)
        self.assertEqual(s.m.phase, 'PARKED')
        robot = s.m.frame(self.now)['robots'][0]
        self.assertEqual((robot['node'], robot['status'], robot['plan']), (target, 'IDLE', []))

    def test_direct_shelf_order_then_patch_after_confirmed_stop(self):
        order = self.drive('이동 D02', 'D02')
        self.assertEqual(order['nodes'], ['D07', 'N07', 'N02', 'D02'])
        self.park(order, [dict(type='turn', kind='spur_out', cmd='right'),
                          dict(type='patch', color='blue'),
                          dict(type='turn', kind='spur_in', cmd='right')], 'rev')
        self.assertEqual(self.station.m.last_confirmed[0], 'D02')
        for command in ('이동 N03', '이동 N03 wrong', '이동 D02 '+order['order_id']):
            with self.subTest(command=command), self.assertRaises(ValueError):
                self.station.submit(command)
        self.assertEqual(len(self.packets), 1)
        following = self.drive('이동 N03 ' + order['order_id'], 'N03')
        self.assertEqual(following['nodes'][:2], ['D02', 'N02'])
        self.assertNotEqual(following['order_id'], order['order_id'])
        self.assertEqual(len(self.packets), 2)

    def test_endpoint_pose_and_stop_without_parent_observation_cannot_finish(self):
        s = self.station
        order = self.drive('이동 D02', 'D02')
        scope = dict(robot_session=self.idle['robot_session'], map_id=MAP,
                     order_id=order['order_id'], seq=order['seq'])
        x, y = s.m.geom.nodes['D02']
        final = dict(self.idle, **scope)
        final.update(ts=1.1, last_node='D02', released_until='D02',
                     pose=dict(x=x, y=y, th=None, src='node'))
        s.receive('state', final, self.now)
        s.receive('event', dict(scope, type='rear_clear', stopped_at='D02',
                                event_id=order['order_id']+'-end'), self.now)
        s.tick(self.now)
        self.assertIsNotNone(s.m.waiting)
        self.assertIn(s.m.release, s.m.stops)
        self.assertEqual(s.m.phase, 'TO_D02')
        with self.assertRaises(ValueError):
            s.submit('이동 N03 '+order['order_id'])
        self.assertEqual(len(self.packets), 1)

    def test_patch_then_drive_to_its_shelf_requires_previous_order(self):
        first = self.drive('이동 N01', 'N01')
        self.park(first, [dict(type='patch', color='orange')], 'fwd')
        for command in ('이동 D01', '이동 D01 wrong'):
            with self.subTest(command=command), self.assertRaises(ValueError):
                self.station.submit(command)
        second = self.drive('이동 D01 ' + first['order_id'], 'D01')
        self.assertEqual(second['nodes'], ['N01', 'D01'])
        self.assertEqual(len(self.packets), 2)

    def test_charge_spurs_junctions_and_invalid_targets_cannot_dispatch(self):
        for target in ('D07', 'D08', 'J02', 'D99', 'D02 1', 'D02 extra extra'):
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.station.submit('이동 '+target)
        self.assertEqual(self.packets, [])
        self.assertEqual(self.station.m.phase, 'READY')

    def test_shelf_membership_comes_from_active_layout(self):
        raw = self.station.m.map.raw
        # Isolate shelf membership from the separate exact-map guard: this
        # fixture intentionally changes RAW without changing the route table.
        from mapping.patch_routes import PatchRoutes
        with patch.dict(raw, shelf_ids={'N01': [42], 'N08': [43]}), \
                patch('server.charge_trip.load_patch_routes', return_value=PatchRoutes()):
            # Neither an unlisted spur nor a charging spur listed in error is a shelf.
            for target in ('D02', 'D08'):
                with self.subTest(target=target), self.assertRaises(ValueError):
                    self.station.submit('이동 '+target)
            self.assertEqual(self.packets, [])
            self.assertEqual(self.drive('이동 D01', 'D01')['nodes'][-2:], ['N01', 'D01'])

    def test_duplicate_raw_shelf_entry_cannot_dispatch(self):
        raw = self.station.m.map.raw
        edge = next(e for e in raw['edges'] if e['to'] == 'D02')
        with patch.dict(raw, edges=raw['edges']+[dict(edge)]):
            with self.assertRaises(ValueError):
                self.station.submit('이동 D02')
        self.assertEqual(self.packets, [])
        self.assertEqual(self.station.m.phase, 'READY')
