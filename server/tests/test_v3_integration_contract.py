"""Cross-check the checked-in vehicle and dispatcher without loading hardware."""
import copy
import json
from pathlib import Path
import unittest

from agv.link.orders import OrderBook
from agv.link.task_msgs import decode_action
from agv.nav.navmap import NavMap
from server.field_map_compatibility import compare_field_twin_maps, project_field_map_to_twin
from server.field_map_planner import plan_field_route
from server.field_robot_contract import validate_field_robot_order
from server.field_twin_mapping import FieldTwinMapping

ROOT = Path(__file__).resolve().parents[2]
REF = 'mat_ssafy_v3@v0'


def read(path):
    return json.loads((ROOT / path).read_bytes())


class IntegrationContract(unittest.TestCase):
    def setUp(self):
        self.field = read('server/examples/mat_ssafy_v3.json')
        self.nav = NavMap.load(str(ROOT / 'maps/mat_ssafy_v3.json'))

    def test_v3_projection_and_dispatch(self):
        self.assertEqual(self.field, read('maps/mat_ssafy_v3.json'))
        self.assertEqual((20, 22), (len(self.field['nodes']), len(self.field['edges'])))
        twin = read('server/examples/mat_ssafy_v3_unreal_sim.json')
        self.assertEqual(project_field_map_to_twin(self.field), twin)
        config = read('server/examples/field_unreal_v3.json')
        config.pop('field_map_file')
        FieldTwinMapping(self.field, twin, config)
        with self.assertRaises(ValueError):
            FieldTwinMapping(self.field, twin, dict(config, field_map_sha256='0' * 64))
        scaled = copy.deepcopy(twin)
        scaled['nodes'][0]['x'] *= 1000
        for bad in (scaled, dict(twin, map_id='warehouse_01')):
            self.assertFalse(compare_field_twin_maps(self.field, bad)['compatible'])

    def test_v3_costs_and_stops(self):
        checks = 0
        for edge in self.nav.main_edges():
            for goal, node in self.nav.nodes.items():
                if node['kind'] == 'spur_end':
                    continue
                route = plan_field_route(self.field, map_ref=REF, incoming_edge=edge, goal=goal)
                self.assertAlmostEqual(route.distance_mm, self.nav.dist_to(goal)[edge], delta=1e-6)
                checks += 1
        self.assertEqual(336, checks)
        stops = [e for e in self.field['edges'] if e['type'] == 'destination']
        checks = 0
        for start in stops:
            for end in stops:
                if start == end:
                    continue
                route = plan_field_route(self.field, map_ref=REF, incoming_edge=start['id'], goal=end['to'])
                self.assertEqual((start['to'], end['to']), (route.nodes[0], route.nodes[-1]))
                self.assertIsNotNone(self.nav.route_edges(list(route.nodes)))
                checks += 1
        self.assertEqual(56, checks)

    def test_order_roundtrip(self):
        ids = read('agv/config/perception.json')['shelf']['shelf_ids']
        slots = {sid: (shelf, i) for shelf, values in ids.items() for i, sid in enumerate(values, 1)}
        self.assertEqual(set(range(1, 25)), set(slots))
        action = dict(type='pick', slot_id=5, item='milk')
        order = dict(order_id='a' * 128, seq=1, map_id=REF, nodes=['N02', 'D02'],
                     released_until='D02', action_at_end=action)
        validate_field_robot_order(order)
        book = OrderBook(REF)
        payload = json.dumps(order).encode()
        decision = book.check(payload)
        book.commit(decision)
        self.assertEqual('duplicate', book.check(payload).kind)
        task = decode_action(action, order['nodes'], self.nav, slots.get)
        self.assertEqual(('N02', 1, 'load'), (task.shelf, task.slot, task.action))
        with self.assertRaises(ValueError):
            decode_action(dict(action, slot_id=1), order['nodes'], self.nav, slots.get)
        with self.assertRaises(ValueError):
            book.check(dict(order, action_at_end=dict(action, slot_id=6)))
        with self.assertRaises(ValueError):
            OrderBook(REF).check(dict(order, seq=2))
        with self.assertRaises(ValueError):
            OrderBook(REF).check(payload.ljust(65537))
        for bad in (dict(order, seq=0), dict(order, nodes=['D02']),
                    dict(order, nodes=['N02', 'N02', 'D02']), dict(order, order_id='x' * 129),
                    dict(order, nodes=['N02', 'D02'] * 128 + ['N02'])):
            for check in (validate_field_robot_order, OrderBook(REF).check):
                with self.assertRaises(ValueError):
                    check(bad)
