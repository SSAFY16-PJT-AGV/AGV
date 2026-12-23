"""Patch-route agreement is required before constructing a physical-1 order."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agv.nav import NavMap
from mapping.patch_routes import PatchRoutes
from server.charge_trip import plan_trip
from server.empty_trip import MAP, RAW
from server.field_map_planner import plan_field_route
from server.patch_route_orders import load_patch_routes, mapped_leg


class PatchRouteOrders(unittest.TestCase):
    def setUp(self):
        self.graph = NavMap(RAW)
        self.book = load_patch_routes(RAW)

    def test_directional_segments_match_all_reachable_physical_plans(self):
        graph = self.graph
        patches = [n for n in graph.nodes if graph.kind(n) == 'patch']
        spurs = [n for n in graph.nodes if graph.kind(n) == 'spur_end']
        checked = 0
        for start in patches + spurs:
            entries = ([graph.entry_at(start)['id']] if graph.kind(start) == 'spur_end'
                       else graph.edges_into(start))
            for entry in entries:
                for target in patches + spurs:
                    if start == target:
                        continue
                    try:
                        leg = plan_field_route(RAW, map_ref=MAP, incoming_edge=entry, goal=target)
                    except ValueError:
                        continue
                    with self.subTest(start=start, entry=entry, target=target):
                        self.assertEqual(mapped_leg(leg, graph, self.book), list(leg.nodes))
                        checked += 1
        self.assertGreater(checked, 300)

    def test_2nd_robot_observations_are_not_used_to_construct_the_order(self):
        with patch.object(PatchRoutes, 'observations_02', side_effect=AssertionError('not a drive input')):
            order = plan_trip('0123456789abcdef', 'D07', 'E_D07', ['N04'])[1]
        self.assertEqual(order['nodes'], ['D07', 'N07', 'N01', 'J02', 'J03', 'N04'])
        self.assertEqual(order['released_until'], 'N04')
        self.assertEqual(order['action_at_end'], {'type': 'none'})

    def test_different_direction_or_path_is_rejected(self):
        leg = plan_field_route(RAW, map_ref=MAP, incoming_edge='E_D07', goal='N04')
        original = self.book.route

        def wrong_direction(*args, **kwargs):
            result = original(*args, **kwargs)
            result['edges'][0] += '~r'
            return result

        with patch.object(self.book, 'route', side_effect=wrong_direction):
            with self.assertRaisesRegex(ValueError, 'disagrees'):
                mapped_leg(leg, self.graph, self.book)

    def test_mismatched_loaded_or_server_map_cannot_plan(self):
        changed = copy.deepcopy(RAW)
        changed['nodes'][0]['x'] += 0.001
        with self.assertRaisesRegex(ValueError, 'loaded server map'):
            load_patch_routes(changed)
        with tempfile.TemporaryDirectory() as folder:
            bad_map = Path(folder) / 'map.json'
            bad_map.write_text(json.dumps(changed), encoding='utf-8')
            with patch('server.patch_route_orders.SERVER_MAP', bad_map):
                with self.assertRaisesRegex(ValueError, 'do not match'):
                    load_patch_routes(RAW)


if __name__ == '__main__':
    unittest.main()
