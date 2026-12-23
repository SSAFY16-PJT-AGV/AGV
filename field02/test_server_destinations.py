"""Offline physical-2 order contract, with simulated arrivals and no devices.

The navigator gets synthetic landmark and stop evidence, not camera frames.
This verifies neither a real N06 start nor the physical turn or braking distance.
"""
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import MagicMock, Mock, mock_open, patch
import uuid

from agv import robotcfg
from agv.link import FakeLink, LinkController
from agv.nav import Navigator
from agv.nav.navigator import ConfirmedWestStart
from agv.runner import ExploreRunner
from field02.station_checks import assert_order
from server.charge_trip import MAP, RAW, plan_trip, start_edge
from server.field_map_planner import plan_field_route
from server.field_station import FieldStation


SESSION = '0123456789abcdef'
ROUTE = ['N06', 'J06', 'J07', 'N03', 'N02']
ROBOT = 'physical-2'


class ServerDestinations(unittest.TestCase):
    def prepare(self, fixed=False, west=False):
        # No session folder, credentials, real journals, broker or monitor.
        config = dict(session=SESSION, slot='02', robot_id=ROBOT)
        if fixed:
            config['stops'] = ['N03', 'N02']
        folder = MagicMock()
        file = folder.__truediv__.return_value
        file.exists.return_value = False
        file.is_file.return_value = True
        file.read_text.return_value = json.dumps(config)
        file.open = mock_open()
        with patch('server.charge_trip.Path', return_value=folder), \
                patch('server.empty_trip.Path', return_value=folder):
            self.station = FieldStation(folder, SESSION, choose=not fixed, slot='02')
        s = self.station
        self.now = 1.
        self.enterContext(patch('server.field_station.time', NS(
            monotonic=lambda: self.now, time=lambda: self.now)))
        s.link = True
        s.watchers[1] = self.now
        s.client = NS(publish=self.publish_order)
        self.sent, self.reports = [], []
        self.link = FakeLink(ROBOT)
        self.link.hold_ready = True
        self.link.publish_observation = lambda data: self.queue('obs', data)
        self.link.publish_event = lambda data: self.queue('event', data)
        self.link.publish_state = lambda data: self.queue('state', data)
        self.west = west
        if west:
            self.enterContext(patch('agv.nav.navigator.time', NS(monotonic=lambda: self.now)))
            proof = ConfirmedWestStart(ROBOT, 'N06', 'E6', uuid.uuid4().hex,
                                       'b' * 64, True, True, True, self.now)
            self.nav = Navigator.from_confirmed_start(s.m.map, proof)
        else:
            self.nav = Navigator(s.m.map, start='N06', start_dir='r', goal='N06',
                                 hold_at_end=True, stop_offset_mm=75.)
            self.nav.on_patch('yellow', 0.)
        self.runner = ExploreRunner(robotcfg.resolve(robot=ROBOT).cfg, Mock(),
                                    explorer=self.nav, robot_id=ROBOT)
        if not west:
            self.runner.odo = self.nav.pop_stop()['pos']
        self.ctl = LinkController(self.link, self.nav, RAW, start_node='N06')
        self.ctl.station_session = SESSION
        self.ctl.attach(self.runner)
        s.receive('conn', 'online', self.now)

    def queue(self, kind, data):
        self.reports.append((kind, json.loads(json.dumps(data))))
        return True

    def publish_order(self, topic, payload, *, qos, retain):
        self.assertEqual((topic, qos, retain), ('agv/physical-2/order', 1, False))
        wire = payload.encode('utf8')
        order = json.loads(wire)
        self.assertEqual(order['action_at_end'], {'type': 'none'})
        self.assertEqual(order['map_id'], MAP)
        self.sent.append(order)
        self.link.send(wire)
        return NS(rc=0)

    def arrive_eastbound(self):
        # Deliberately separate the test's confirmed-node fixture from the
        # ordinary --start approach report. Only the former has arrival evidence.
        m = self.station.m
        x, y = m.geom.nodes['N06']
        th = round(m.geom.heading_at_end('E7~r'), 1)
        pose = dict(x=x, y=y, th=th, src='node')
        self.assertEqual(start_edge(m.map, m.geom, 'N06', pose), 'E7~r')
        idle = dict(self.ctl.state(self.now), pose=pose)
        self.station.receive('state', idle, self.now)
        self.assertEqual((m.phase, m.origin), ('READY', ('N06', 'E7~r')))

    def cycle(self, omit=None):
        self.now = round(self.now + .3, 2)
        self.station.watchers[1] = self.now
        self.ctl.step(self.now)
        if self.west:
            self.assertEqual(assert_order(self.ctl), self.sent[0])
        self.assertIsNone(self.ctl.rejected)
        self.assertIsNone(self.ctl.error)
        for kind, msg in self.reports:
            if kind != omit:
                self.station.receive(kind, msg, self.now)
        self.reports.clear()
        self.station.tick(self.now)

    def follow_to_red(self, omit=None):
        self.cycle()
        r = self.runner
        self.assertEqual(self.ctl.n_orders, 1)
        if self.west:
            self.assertEqual((r.state, self.nav._uturn, self.nav.n_obs), ('follow', None, 0))
            self.assertIsNone(getattr(r, '_piv', None))
        else:
            self.assertEqual((r.state, r._piv['kind'], r._piv['side']), ('pivot', 'uturn', 'left'))
            # Old-edge interpolation while turning must not advance the display.
            self.assertEqual(self.station.m.frame(self.now)['robots'][1]['node'], 'N06')
            # Simulate a completed turn. No motor commands or timing assumptions.
            r._rejoin(NS(patch_fracs={}), 160.)
        self.assertEqual(self.nav.where()['edge'], 'E7')
        self.cycle()
        r.odo += self.nav.m.edges['E7']['len']
        self.nav.on_split('left', r.odo)
        self.assertEqual(self.nav.where()['edge'], 'E8')
        obs = r.route_observations
        obs.row([110., 210.], True)
        obs.row([112.], True)
        obs.split('left', 'left')
        self.cycle()
        r.odo += self.nav.m.edges['E8']['len']
        self.nav.on_merge(r.odo)
        self.assertEqual(self.nav.where()['edge'], 'E9')
        self.stop_on_patch('red', 'N03', 'E9', omit)

    def stop_on_patch(self, color, node, edge, omit=None):
        r = self.runner
        r.odo += self.nav.m.edges[edge]['len']
        self.nav.on_patch(color, r.odo)
        r.route_observations.patch(color)
        request = self.nav.pop_stop()
        self.assertEqual((request['node'], request['reason']), (node, 'nav_hold'))
        r.odo = request['pos']
        self.assertTrue(r.hold(request['reason']))
        self.cycle(omit)

    def finish_blue(self):
        self.cycle()
        self.assertEqual(self.ctl.n_orders, 2)
        self.assertEqual(self.nav.where()['edge'], 'E10')
        self.stop_on_patch('blue', 'N02', 'E10')
        m = self.station.m
        self.assertEqual((m.phase, m.evidence.location), ('PARKED', ('N02', 'E10')))
        self.assertEqual(m.route_check['verdict'], 'verified')
        self.assertEqual(len(self.sent), 2)
        self.assertFalse(self.link.tasks)

    def test_approach_or_unconfirmed_heading_cannot_start(self):
        self.prepare()
        s = self.station
        idle = self.ctl.state(self.now)
        self.assertEqual(idle['pose']['src'], 'start')
        for pose in (idle['pose'], dict(idle['pose'], src='node', th=None),
                     dict(idle['pose'], src='node', th=0.), dict(idle['pose'], src='interp')):
            with self.subTest(pose=pose), self.assertRaises(ValueError):
                start_edge(s.m.map, s.m.geom, 'N06', pose)
        s.receive('state', idle, self.now)
        with self.assertRaises(ValueError):
            s.submit('이동 N03')
        self.assertFalse(self.sent)

    def test_choose_each_destination_after_a_verified_stop(self):
        self.prepare()
        self.arrive_eastbound()
        s = self.station
        first = s.submit('이동 N03')
        self.assertEqual(first, plan_trip(SESSION, 'N06', 'E7~r', ['N03'])[1])
        self.assertEqual(self.sent[0]['nodes'], ROUTE[:-1])
        self.follow_to_red()
        self.assertEqual((s.m.phase, s.m.evidence.location), ('PARKED', ('N03', 'E9')))
        self.assertEqual(s.m.route_check['tracked_branches'], ['left'])
        for cmd in ('이동 N02', '이동 N02 wrong-id'):
            with self.assertRaises(ValueError):
                s.submit(cmd)
        self.assertEqual(len(self.sent), 1)
        second = s.submit('이동 N02 ' + first['order_id'])
        self.assertNotEqual(second['order_id'], first['order_id'])
        self.assertEqual((second['nodes'], second['seq']), (ROUTE[-2:], 1))
        self.finish_blue()

    def test_confirmed_west_stop_to_red_without_any_turn_or_patch_replay(self):
        self.prepare(west=True)
        s = self.station
        idle = self.ctl.state(self.now)
        self.assertIsNone(assert_order(self.ctl))
        self.assertEqual(idle['pose'], dict(x=1493., y=868., th=-178.9, src='node'))
        self.assertEqual(start_edge(s.m.map, s.m.geom, 'N06', idle['pose']), 'E6')
        self.assertEqual((idle['dir'], idle['obs_id'], self.nav.n_obs), ('fwd', 0, 0))
        s.receive('state', idle, self.now)
        self.assertEqual((s.m.phase, s.m.origin), ('READY', ('N06', 'E6')))
        first = s.submit('이동 N03')
        self.assertEqual(first, plan_trip(SESSION, 'N06', 'E6', ['N03'])[1])
        self.follow_to_red()
        self.assertEqual((s.m.phase, s.m.evidence.location), ('PARKED', ('N03', 'E9')))
        self.assertEqual(s.m.route_check['tracked_branches'], ['left'])
        self.assertEqual(s.m.route_check['verdict'], 'verified')

    def test_two_fixed_stops_release_same_order_only_after_wait(self):
        self.prepare(fixed=True)
        self.arrive_eastbound()
        leg = plan_field_route(RAW, map_ref=MAP, incoming_edge='E7~r', goal='N03')
        self.assertEqual(tuple(leg.edge_ids), ('E7', 'E8', 'E9'))
        orders = plan_trip(SESSION, 'N06', 'E7~r', ['N03', 'N02'])
        self.assertEqual(orders[1]['nodes'], ROUTE)
        self.assertEqual(orders[1]['released_until'], 'N03')
        self.station.submit('이동')
        self.follow_to_red()
        for _ in range(3):
            self.cycle()
        self.assertEqual(self.sent, [orders[1]])
        self.cycle()
        self.assertEqual(self.sent, [orders[1], orders[2]])
        self.assertEqual(orders[2]['released_until'], 'N02')
        self.finish_blue()

    def test_missing_rear_clear_blocks_next_destination(self):
        self.prepare()
        self.arrive_eastbound()
        first = self.station.submit('이동 N03')
        self.follow_to_red(omit='event')
        self.assertNotEqual(self.station.m.phase, 'PARKED')
        with self.assertRaises(ValueError):
            self.station.submit('이동 N02 ' + first['order_id'])
        self.assertEqual(self.sent, [first])


if __name__ == '__main__':
    unittest.main()
