"""Offline all-pairs field orders, including directed starts and synthetic stops.

The starting pose, sensor events, completed turns and arrival are fixtures.
This exercises the team planner, station, wire contract and navigator. It
does not approve a physical start, estimate steering or test a camera.
"""
import io
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from agv import robotcfg
from agv.link import FakeLink, LinkController, MapGeometry
from agv.nav import NavMap, Navigator
from agv.runner import ExploreRunner
from field02.station_vehicle import mapped_controller, check_mapped
from server.charge_trip import MAP, RAW, plan_trip, start_edge
from server.field_map_planner import plan_field_route
from server.field_station import FieldStation


SESSION = '0123456789abcdef'
ROBOT = 'physical-2'
PATCHES = tuple('N%02d' % i for i in range(1, 9))


class MemoryFolder:
    """A station with inert local settings and no persistent session or logs."""
    def __truediv__(self, name):
        return self

    def is_file(self):
        return True

    def exists(self):
        return False

    def read_text(self, encoding):
        return json.dumps(dict(session=SESSION, robot_id=ROBOT, slot='02'))

    def open(self, mode, encoding):
        return io.StringIO()


class AllDestinations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph = NavMap(RAW)
        cls.geom = MapGeometry(RAW)
        cls.cfg = robotcfg.resolve(robot=ROBOT).cfg

    def setUp(self):
        self.enterContext(patch('socket.socket', side_effect=AssertionError('no network')))
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('no processes')))
        self.enterContext(patch('server.field_station.time', SimpleNamespace(monotonic=lambda: self.now,
                                                                            time=lambda: self.now)))

    def starts(self):
        self.assertCountEqual(self.graph.by_color.values(), PATCHES)
        for node in PATCHES:
            entries = self.graph.edges_into(node)
            self.assertCountEqual([self.graph.dir(e) for e in entries], ['f', 'r'])
            for edge in entries:
                x, y = self.geom.nodes[node]
                heading = round(self.geom.heading_at_end(edge), 1)
                pose = dict(x=x, y=y, th=heading, src='node')
                self.assertEqual(start_edge(self.graph, self.geom, node, pose), edge)
                yield node, edge, pose

    def test_start_requires_heading_and_a_distinct_destination(self):
        for node, entry, pose in self.starts():
            with self.subTest(node=node, entry=entry):
                with self.assertRaises(ValueError):
                    plan_trip(SESSION, node, entry, [node])
                for wrong in (dict(pose, th=None), dict(pose, src='start')):
                    with self.assertRaises(ValueError):
                        start_edge(self.graph, self.geom, node, wrong)

    def _station(self, node, entry, pose, nodes, mapped):
        self.now = 1.
        self.station = None
        self.orders, self.reports = [], []
        self.link = FakeLink(ROBOT)
        self.link.hold_ready = True
        self.link.disconnect_pending = lambda: False
        self.link.publish_observation = lambda data: self._report('obs', data)
        self.link.publish_event = lambda data: self._report('event', data)
        self.link.publish_state = lambda data: self._report('state', data)
        if mapped:
            storage = MemoryFolder()
            with patch('server.charge_trip.Path', return_value=storage), \
                    patch('server.empty_trip.Path', return_value=storage):
                self.station = FieldStation(storage, SESSION, choose=True, slot='02')
            station = self.station
            station.link = True
            station.watchers[1] = self.now
            station.client = SimpleNamespace(publish=self._wire)
            self.ctl = mapped_controller(self.graph, self.cfg, self.link, SESSION, [node, entry, nodes])
            self.runner = self.ctl.runner
            self.assertFalse(check_mapped(self.ctl))
            self.assertEqual(self.ctl.nav.n_obs, 0)
            station.receive('conn', 'online', self.now)
            idle = self.ctl.state(self.now)
            self.assertEqual(idle['pose'], pose)
            station.receive('state', idle, self.now)
            self.assertEqual((station.m.phase, station.m.origin), ('READY', (node, entry)))
            return self.ctl.nav
        # Feed a virtual approach and stop, with the exact directed edge.
        nav = Navigator(self.graph, start=node, start_dir=self.graph.dir(entry),
                        goal=node, hold_at_end=True, stop_offset_mm=75.)
        nav.on_patch(self.graph.nodes[node]['color'], 0.)
        self.runner = ExploreRunner(self.cfg, Mock(), explorer=nav, robot_id=ROBOT)
        self.runner.odo = nav.pop_stop()['pos']
        self.ctl = LinkController(self.link, nav, RAW, start_node=node)
        self.ctl.attach(self.runner)
        # Ordinary starts are navigation-only fixtures, not field evidence.
        self.assertEqual(self.ctl.state(self.now)['pose']['src'], 'start')
        return nav

    def _report(self, kind, data):
        self.reports.append((kind, json.loads(json.dumps(data))))
        return True

    def _wire(self, topic, payload, *, qos, retain):
        if topic.endswith('/hold'):
            self.fail('unexpected route hold: '+str(self.station.m.reason))
        self.assertEqual((topic, qos, retain), ('agv/physical-2/order', 1, False))
        self.orders.append(json.loads(payload))
        self.link.send(payload.encode('utf8'))
        return SimpleNamespace(rc=0)

    def _cycle(self):
        self.now += .25
        self.ctl.step(self.now)
        self.assertIsNone(self.ctl.error)
        self.assertIsNone(self.ctl.rejected)
        if self.station is None:
            self.reports.clear()
            return
        self.assertTrue(check_mapped(self.ctl))
        self.station.watchers[1] = self.now
        for kind, data in self.reports:
            self.station.receive(kind, data, self.now)
        self.reports.clear()
        self.station.tick(self.now)

    def _trip(self, start, entry, pose, destination, mapped):
        graph = self.graph
        path = plan_field_route(RAW, map_ref=MAP, incoming_edge=entry, goal=destination)
        plans = plan_trip(SESSION, start, entry, [destination])
        self.assertEqual(set(plans), {1})
        nodes = list(path.nodes)
        self.assertEqual((nodes[0], nodes[-1]), (start, destination))
        self.assertEqual(len(nodes), len(set(nodes)))
        self.assertEqual(plans[1], dict(order_id=SESSION+'-transit', seq=1, map_id=MAP,
                                       nodes=nodes, released_until=destination, action_at_end={'type': 'none'}))
        nav = self._station(start, entry, pose, nodes, mapped)
        if mapped:
            self.assertEqual(self.station.submit('이동 '+destination), plans[1])
        else:
            self._wire('agv/physical-2/order', json.dumps(plans[1]), qos=1, retain=False)
        self.assertEqual(self.orders, [plans[1]])
        self._cycle()
        self.assertEqual((self.ctl.n_orders, nav.route, nav.target), (1, nodes, destination))
        turning = graph.dir(entry) != graph.dir(path.edge_ids[0])
        if turning:
            self.assertEqual(graph.rev(entry), path.edge_ids[0])
            self.assertEqual((self.runner.state, self.runner._piv['kind']), ('pivot', 'uturn'))
            self.assertEqual(nav._uturn['edge'], path.edge_ids[0])
            if mapped:
                pivot = self.ctl.state(self.now)
                self.assertEqual(pivot['last_node'], start)
                self.assertTrue(all(pivot[k] is None for k in ('next_node', 'edge', 'progress', 'pose')))
            spur_side = graph.spur_side_at(start, graph.dir(entry))
            if spur_side:
                self.assertEqual(self.runner._piv['side'], 'left' if spur_side == 'right' else 'right')
            self.runner._rejoin(SimpleNamespace(patch_fracs={}), 160.)
            self._cycle()
        self.assertEqual(self.runner.state, 'follow')
        self.assertIsNone(nav._uturn)
        obs = self.runner.route_observations
        for i, eid in enumerate(path.edge_ids):
            edge = graph.edges[eid]
            node = edge['to']
            self.assertEqual((edge['from'], node), (nodes[i], nodes[i+1]))
            self.assertFalse(edge['spur'])
            self.assertIsNone(nav.spur)
            self.assertEqual(nav.where()['edge'], eid)
            self.runner.odo += edge['len']
            kind = graph.kind_seen(node, edge['dir'])
            if kind == 'split':
                side = nav.choose_split(self.runner.odo)
                self.assertEqual(graph.branches_seen(node, edge['dir'])[side], path.edge_ids[i+1])
                nav.on_split(side, self.runner.odo)
                obs.row([110., 210.], True)
                obs.row([112. if side == 'left' else 208.], True)
                obs.split(side, side)
            elif kind == 'merge':
                nav.on_merge(self.runner.odo)
            else:
                self.assertEqual(kind, 'patch')
                color = graph.nodes[node]['color']
                nav.on_patch(color, self.runner.odo)
                obs.patch(color)
            request = nav.pop_stop()
            if node != destination:
                self.assertIsNone(request)
            else:
                self.assertEqual((request['node'], request['reason']), (destination, 'nav_hold'))
                self.runner.odo = request['pos']
                self.assertTrue(self.runner.hold('nav_hold'))
            self._cycle()
        self.assertTrue(self.ctl.book.finished)
        self.assertFalse(self.link.tasks)
        final = self.ctl.state(self.now)
        self.assertEqual((final['last_node'], nav.at_node), (destination, destination))
        self.assertEqual((final['status'], final['pose']['src']), ('IDLE', 'node'))
        self.assertEqual((final['order_id'], final['seq']), (plans[1]['order_id'], 1))
        self.assertTrue(all(final[k] is None for k in ('edge', 'next_node', 'task', 'carrying')))
        self.assertEqual(self.orders, [plans[1]])
        if mapped:
            mission = self.station.m
            self.assertEqual(mission.phase, 'PARKED', mission.reason)
            self.assertEqual(mission.evidence.location, (destination, path.edge_ids[-1]))
            self.assertEqual(mission.route_check['verdict'], 'verified')
        return turning

    def _all_trips(self, mapped):
        total = turns = 0
        for origin, entry, pose in self.starts():
            for target in PATCHES:
                if origin == target:
                    continue
                with self.subTest(origin=origin, entry=entry, target=target):
                    turns += self._trip(origin, entry, pose, target, mapped)
                    total += 1
        self.assertEqual((total, turns), (112, 40))

    def test_112_directed_empty_trips(self):
        self._all_trips(mapped=False)

    def test_112_mapped_station_trips(self):
        self._all_trips(mapped=True)

    def test_mapped_route_excludes_spur_wrong_entry_and_jumps(self):
        for plan in (['N07', 'E5', ['N07', 'N01']],
                     ['N07', 'E11', ['N07', 'N08']],
                     ['N08', 'E5', ['N08', 'N08']],
                     ['N08', 'E5', ['N08', 'D08', 'N06']]):
            with self.subTest(plan=plan), self.assertRaises(RuntimeError):
                mapped_controller(self.graph, self.cfg, FakeLink(ROBOT), SESSION, plan)

    def test_mapped_unexpected_destination_and_disconnect_block_execution(self):
        origin, entry, pose = next(item for item in self.starts() if item[:2] == ('N07', 'E11'))
        planned = plan_trip(SESSION, origin, entry, ['N08'])[1]['nodes']
        self._station(origin, entry, pose, planned, True)
        self.link.disconnect_pending = lambda: True
        with self.assertRaises(RuntimeError):
            check_mapped(self.ctl)
        self._station(origin, entry, pose, planned, True)
        self.station.submit('이동 N01')
        self.ctl.step(self.now+.25)
        with self.assertRaises(RuntimeError):
            check_mapped(self.ctl)


if __name__ == '__main__':
    unittest.main()
