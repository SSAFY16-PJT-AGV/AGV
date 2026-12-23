"""Independent front and object coordinates from the 338 mm shelf drawing."""
import math
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from agv.perception import shelf
from agv.nav import NavMap
from agv.slot_map import SlotMap
from agv.tests.test_shelf_geometry import MAP


class PerShelfCoordinates(unittest.TestCase):
    def setUp(self):
        self.cfg = shelf.load_config()
        self.layout = shelf.ShelfLayout(self.cfg, map_ref='mat_ssafy_v3@v0')

    def test_command_and_observation_use_same_plan(self):
        plan = SlotMap(NavMap.load(MAP))
        for sid in self.layout.shelves:
            self.assertEqual(plan.arc(sid), self.layout.arc(sid))
        # A measurement between the two middle faces matches neither.
        self.assertIsNone(self.layout.locate('N02', 35, 0))
        self.assertIsNone(self.layout.locate('N02', 30, -200))
        for k in (1, 2, 3, 4):
            u, v = self.layout.frame('N02', k).point(35, -6)
            slot, depth, lateral = self.layout.locate('N02', u, v)
            self.assertEqual(k, slot)
            self.assertAlmostEqual(35, depth)
            self.assertAlmostEqual(-6, lateral)

    def test_mixed_plan_and_variable_slot_counts(self):
        sh = self.cfg['shelf']
        sh['shelf_ids'] = {'L': [1, 2, 3], 'R': [4, 5]}
        sh['map_arcs']['mixed'] = [dict(sh['map_arcs']['mat_ssafy_v3@v0'][0], shelves=['R'],
                                        angles_deg=[36, -29])]
        layout = shelf.ShelfLayout(self.cfg, map_ref='mixed')
        self.assertIsNone(layout.arc('L'))
        self.assertEqual((0, 70, 0), layout.frame('L', 1))
        self.assertEqual((3, 31, -2), layout.locate('L', 31, -72))
        self.assertEqual(36, layout.frame('R', 1).yaw_deg)
        for sid, n in [('L', 3), ('R', 2)]:
            out = shelf.perceive_shelf(None, self.cfg, None, {}, layout, (np.eye(3), np.zeros(3)),
                                       expect_shelf=sid, markers=[])
            self.assertEqual([{'slot': i + 1, 'state': 'unknown'} for i in range(n)], out['slots'])

    def observation(self, front_slots, items):
        # Centre of curvature at (39, -11) and shelf rotated 8 degrees.
        markers, raw = [], {}
        def add(mid, k, radius, z):
            theta = math.radians((45, 15, -15, -45)[k - 1] + 8)
            normal = np.array([-math.cos(theta), -math.sin(theta), 0.])
            pos = np.array([39., -11., z]) - radius * normal
            markers.append(SimpleNamespace(id=mid, side_px=50))
            raw[mid] = [(np.column_stack(([0., 0., 1.], np.cross(normal, [0., 0., 1.]), normal)), pos, 0.)]
        for k in front_slots:
            add(k + 4, k, 145., 82.)
        for k, mid in items:
            add(mid, k, 160., 120.)
        with patch.object(shelf.aruco, 'estimate_pose', side_effect=lambda m, *args: raw[m.id]):
            return shelf.perceive_shelf(None, self.cfg, None, {}, self.layout, (np.eye(3), np.zeros(3)),
                                        expect_shelf='N02', markers=markers)

    def test_outer_item_centers_and_vacant_slot_targets_use_radial_depth(self):
        for fronts in ([1, 2, 3, 4], [1, 3], [1], [4]):
            result = self.observation(fronts, [(1, 30), (4, 31)])
            self.assertTrue(result['shelf']['ok'])
            self.assertAlmostEqual(8., result['shelf']['yaw_deg'])
            self.assertAlmostEqual(182.6, result['shelf']['x_mm'])
            self.assertAlmostEqual(9.2, result['shelf']['y_mm'])
            self.assertEqual('milk', result['slots'][0]['state'])
            self.assertEqual('tissue', result['slots'][3]['state'])
            for k, deg in enumerate([53, 23, -7, -37]):
                item = result['slots'][k]
                x, y, z = item['center_mm']
                self.assertAlmostEqual(39. + 180. * math.cos(math.radians(deg)), x, delta=.051)
                self.assertAlmostEqual(-11. + 180. * math.sin(math.radians(deg)), y, delta=.051)
                self.assertEqual(120. if k in (0, 3) else 100., z)
                self.assertAlmostEqual(deg, item['yaw_deg'])

    def test_fronts_inconsistent_with_plan_return_unknown(self):
        # Two different slots reporting the same face cannot establish a valid shelf.
        obs = [(k, np.array([140., 22., 82.]), np.array([-1., 0., 0.])) for k in (1, 4)]
        self.assertIsNone(shelf._fit_shelf(obs, self.layout, 'N02'))

    def test_existing_observation_entry_selects_the_active_map_geometry(self):
        from agv import explore
        nav = NavMap.load(MAP)
        with patch('agv.arm.saved_pose', return_value={}):
            tasks = explore._make_tasks(None, {}, 'physical-1', None, navmap=nav)
        self.assertEqual(tasks.layout.arc('N02'), SlotMap(nav).arc('N02'))
        self.assertEqual(tasks.layout.frame('N02', 4).yaw_deg, -45.)

    def test_simulated_camera_offsets_never_change_the_driving_pose(self):
        from agv.tools import shelfsim
        from contextlib import redirect_stdout
        import io
        original = self.cfg['observe_pose']['servo_angles'].copy()
        for pan, slots in [(30, [1, 2]), (-30, [3, 4])]:
            with self.subTest(pan=pan), patch.object(shelfsim, 'load_config', return_value=self.cfg), \
                    patch.object(shelfsim, 'perceive_shelf', wraps=shelf.perceive_shelf) as observe, \
                    redirect_stdout(io.StringIO()):
                results = []
                def record(*args, **kwargs):
                    results.append(shelf.perceive_shelf(*args, **kwargs))
                    return results[-1]
                observe.side_effect = record
                status = shelfsim.main(['--map', MAP, '--shelf', 'N02', '--n', '1', '--seed', '2',
                                        '--pan', str(pan), '--tilt', '8', '--p-empty', '0',
                                        '--stop-xy', '0', '--stop-yaw', '0'])
                self.assertEqual(status, 0)
                self.assertEqual(results[0]['shelf']['slot_markers'], slots)
                self.assertEqual(self.cfg['observe_pose']['servo_angles'], original)

    def test_view_count_and_empty_slot_heading_reach_the_task_boundary(self):
        from agv.task.decide import view_from_perception
        from agv.task.model import Task
        from agv.tests.test_task import TestExecutor
        view = self.observation([1, 2, 3, 4], [])
        self.assertEqual(view_from_perception(view, 'N02', self.layout).slots[4].yaw_deg, -37.)
        self.assertEqual(view['slots'][3]['state'], 'unknown')
        # Isolate the executor's orientation handling with a confirmed vacancy.
        view['slots'][3]['state'] = 'empty'
        harness = TestExecutor()
        executor, fake = harness.make(['empty'] * 4)
        executor.layout = self.layout
        executor.carrying = 'milk'
        def sample(*args, **kwargs):
            if fake.states[-1] == 'milk':
                return self.observation([1, 2, 3, 4], [(4, 30)])
            return view
        executor._perceive = sample
        with patch.object(executor.arm, 'start', wraps=executor.arm.start) as issue:
            out = harness.run_task(executor, Task('unload', 'N02', 4, None))
        self.assertTrue(out.ok)
        cmd, = [call[0][0] for call in issue.call_args_list if call[0][0]['op'] == 'place']
        self.assertEqual(cmd['yaw_deg'], -37.)
        self.assertEqual(cmd['shelf_yaw_deg'], 8.)
