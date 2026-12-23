"""No camera, inventory service or servo required."""
from pathlib import Path
import unittest

from agv.nav import NavMap
from agv.slot_map import SlotMap


def warehouse():
    return dict(map_id='warehouse', version=7,
                shelf_ids={'rack-west': [40, 91, 44, 57, 14], 'B': [16]},
                nodes=[dict(id='rack-west', kind='patch', spur=dict(node='stop-X')),
                       dict(id='stop-X', kind='spur_end', spur_of='rack-west'),
                       dict(id='B', kind='tee'), dict(id='rear', kind='spur_end')],
                edges=[{'from': 'rack-west', 'to': 'stop-X'}, {'from': 'B', 'to': 'rear'}])


class SlotMapTests(unittest.TestCase):
    def test_shared_configuration_matches_v3_slot_ids_and_non_product_shelves(self):
        path = Path(__file__).resolve().parents[2] / 'maps' / 'mat_ssafy_v3.json'
        slots = SlotMap(NavMap.load(str(path)))
        self.assertEqual(slots.map_ref, 'mat_ssafy_v3@v0')
        self.assertEqual(slots.destination('N01', 1), 'D01')
        self.assertEqual(slots.destination('N06', 4), 'D06')
        self.assertEqual(slots.slot_id('N02', 3), 7)
        self.assertEqual(slots.slot_of(7), ('N02', 3))

    def test_non_numeric_ids_different_sizes_and_non_sequential_global_ids(self):
        slots = SlotMap(NavMap(warehouse()))
        self.assertEqual(slots.map_ref, 'warehouse@v7')
        self.assertEqual(slots.destination('rack-west', 5), 'stop-X')
        self.assertEqual(slots.slot_id('rack-west', 5), 14)
        self.assertEqual(slots.slot_of(91), ('rack-west', 2))
        self.assertEqual(slots.destination('B', 1), 'rear')
        for shelf, slot in [('B', 2), ('rack-west', 6), ('N01', 1), ([], 1),
                            ('B', True), ('B', 1.0), ('B', '1'), ('B', 0), ('B', -1)]:
            with self.subTest(shelf=shelf, slot=slot), self.assertRaises(ValueError):
                slots.destination(shelf, slot)

    def test_explicit_layout_overrides_map_and_ignores_unrelated_missing_racks(self):
        slots = SlotMap(NavMap(warehouse()), {'B': [1, 2], 'other': [3]})
        self.assertEqual(slots.slot_id('B', 2), 2)
        for shelf in ('rack-west', 'other'):
            with self.assertRaises(ValueError):
                slots.destination(shelf, 1)
        for bad in [True, 1.0, '1', 3, 16, []]:
            with self.assertRaises(ValueError):
                slots.slot_of(bad)

    def test_invalid_explicit_map_layout_never_falls_back(self):
        for invalid in [None, [], {}, {'': [1]}, {'B': []}, {'B': '1'}, {'B': [True]},
                        {'B': [0]}, {'B': [1.0]}, {'B': [1, 1]}, {'B': [1], 'rack-west': [1]}]:
            with self.subTest(layout=invalid), self.assertRaises(ValueError):
                SlotMap(NavMap(dict(warehouse(), shelf_ids=invalid)))

    def test_charging_role_or_purpose_disqualifies_even_configured_node(self):
        for index, props in [(0, dict(role='charge_agv01')), (1, dict(purpose='charging'))]:
            raw = warehouse()
            raw['nodes'][index].update(props)
            with self.assertRaises(ValueError):
                SlotMap(NavMap(raw)).destination('rack-west', 1)

    def test_inconsistent_or_ambiguous_spur_is_never_a_destination(self):
        for fault in ('missing', 'disagrees', 'wrong_parent', 'shared', 'two_stops', 'duplicate_node'):
            raw = warehouse()
            if fault == 'missing':
                raw['edges'].pop(0)
            elif fault == 'disagrees':
                raw['nodes'][0]['spur']['node'] = 'rear'
            elif fault == 'wrong_parent':
                raw['nodes'][1]['spur_of'] = 'B'
            elif fault == 'shared':
                raw['edges'].append({'from': 'B', 'to': 'stop-X'})
            elif fault == 'two_stops':
                raw['edges'].append({'from': 'rack-west', 'to': 'rear'})
            elif fault == 'duplicate_node':
                raw['nodes'].append(dict(raw['nodes'][1]))
            with self.subTest(fault=fault), self.assertRaises(ValueError):
                SlotMap(NavMap(raw)).destination('rack-west', 1)
