import copy
import json
from pathlib import Path
import unittest

from agv.task import carry_paths


CONFIG = Path(__file__).resolve().parents[1] / 'config' / 'robots' / 'physical-1'


class CarryPathsTest(unittest.TestCase):
    def setUp(self):
        with (CONFIG / 'carry.json').open(encoding='utf-8') as f:
            self.carry = json.load(f)
        with (CONFIG / 'arc_shelf.json').open(encoding='utf-8') as f:
            self.shelves = json.load(f)

    def route(self, slot=1, direction='to_grasp'):
        return carry_paths.plan(self.carry, self.shelves, 'N02', slot, direction)

    def test_all_four_round_trip_routes_preserve_taught_endpoints(self):
        for slot, pan, camera in [(1, 360, 758), (2, 484, 760),
                                  (3, 604, 759), (4, 729, 759)]:
            with self.subTest(slot=slot):
                out, back = self.route(slot), self.route(slot, 'to_carry')
                self.assertEqual(out['start'], {'1': 514, '2': 570, '3': 496, '5': 514})
                self.assertEqual(out['end'], {'1': pan, '2': 356, '3': 499, '5': camera})
                self.assertEqual(back['start'], out['end'])
                self.assertEqual(back['end'], out['start'])
                self.assertEqual([s['axis'] for s in out['steps']], [5, 1, 2, 3])
                self.assertEqual([s['axis'] for s in back['steps']], [3, 2, 1, 5])
                self.assertTrue(all(s['speed'] == 150 for s in out['steps'] + back['steps']))
                for route in (out, back):
                    current = dict(route['start'])
                    calls = []
                    def move(axis, target, speed):
                        calls.append((axis, target, speed))
                        current[str(axis)] = target
                        return target
                    result = carry_paths.execute(route, lambda: dict(current), move,
                                                 lambda: True, enabled=True,
                                                 camera_clearance=lambda pos, direction: pos >= 754)
                    self.assertEqual(current, route['end'])
                    self.assertEqual(len(result), 4)
                    self.assertNotIn(4, [call[0] for call in calls])

    def test_disabled_permission_and_wrong_start_never_move(self):
        route = self.route()
        calls = []
        move = lambda *args: calls.append(args)
        with self.assertRaises(RuntimeError):
            carry_paths.execute(route, lambda: route['start'], move, lambda: True)
        with self.assertRaises(RuntimeError):
            carry_paths.execute(route, lambda: route['start'], move, lambda: False, enabled=True,
                                camera_clearance=lambda pos, direction: True)
        wrong = dict(route['start'], **{'2': 580})
        with self.assertRaises(RuntimeError):
            carry_paths.execute(route, lambda: wrong, move, lambda: True, enabled=True,
                                camera_clearance=lambda pos, direction: True)
        self.assertEqual(calls, [])

    def test_bad_feedback_stops_following_axes(self):
        route = self.route()
        calls = []
        def move(axis, target, speed):
            calls.append(axis)
            return target + 9
        with self.assertRaises(RuntimeError):
            carry_paths.execute(route, lambda: route['start'], move, lambda: True, enabled=True,
                                camera_clearance=lambda pos, direction: True)
        self.assertEqual(calls, [5])

    def test_withdrawn_permission_stops_following_axes(self):
        route = self.route()
        calls = []
        def move(axis, target, speed):
            calls.append(axis)
            return target
        with self.assertRaises(RuntimeError):
            carry_paths.execute(route, lambda: route['start'], move,
                                lambda: not calls, enabled=True,
                                camera_clearance=lambda pos, direction: True)
        self.assertEqual(calls, [5])

    def test_invalid_input_and_altered_steps_are_rejected(self):
        with self.assertRaises(ValueError):
            self.route(5)
        wrong = copy.deepcopy(self.carry)
        wrong['ticks']['4'] = 466
        with self.assertRaises(ValueError):
            carry_paths.plan(wrong, self.shelves, 'N02', 1, 'to_grasp')
        route = self.route()
        route['steps'][0]['axis'] = 4
        with self.assertRaises(ValueError):
            carry_paths.execute(route, lambda: route['start'], lambda *args: 0,
                                lambda: True, enabled=True,
                                camera_clearance=lambda pos, direction: True)

    def test_last_record_for_slot_is_used(self):
        newer = copy.deepcopy(self.shelves['records'][0])
        newer['ticks']['1'] = 370
        self.shelves['records'].append(newer)
        self.assertEqual(self.route()['end']['1'], 370)

    def test_camera_clearance_blocks_rotation(self):
        out = self.route()
        current = dict(out['start'])
        calls = []
        def move(axis, target, speed):
            calls.append(axis)
            current[str(axis)] = target
            return target
        with self.assertRaises(RuntimeError):
            carry_paths.execute(out, lambda: dict(current), move, lambda: True,
                                enabled=True, camera_clearance=lambda pos, direction: False)
        self.assertEqual(calls, [5])
        with self.assertRaises(ValueError):
            carry_paths.execute(out, lambda: out['start'], move, lambda: True, enabled=True)


if __name__ == '__main__':
    unittest.main()
