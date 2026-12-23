"""In-memory team map and navigator tests. No camera, motor, MQTT or orders."""
import ast
from pathlib import Path
import unittest
from unittest.mock import patch

from agv import robotcfg
from field02 import east_plan


class EastPlanTests(unittest.TestCase):
    def setUp(self):
        self.cfg = robotcfg.resolve(robot='physical-2').cfg
        self.plan = east_plan.EastPlan(self.cfg)

    def test_embeddable_python36(self):
        source = Path(east_plan.__file__).read_text(encoding='utf8')
        ast.parse(source, feature_version=(3, 6))
        ns = {'__name__': '__main__'}
        exec(compile(source, '<east_plan>', 'exec'), ns)
        self.assertEqual(ns['EastPlan'](self.cfg).nav.where()['edge'], 'E10~r')

    def test_red_then_mainline_right_merge_and_yellow(self):
        for split_mm in (0., 16.4, 90.2):
            with self.subTest(split_mm=split_mm):
                p = east_plan.EastPlan(self.cfg)
                self.assertEqual(p.nav.where()['next_node'], 'N03')
                self.assertIsNone(p.nav.where()['last_node'])
                self.assertEqual(p.nav.allowed, {'E9~r', 'E8~r', 'E7~r'})
                self.assertEqual(p.red(0.), 'E9~r')
                self.assertEqual(p.split(split_mm), 'right')
                self.assertEqual(p.nav.where()['edge'], 'E8~r')
                self.assertEqual(p.merge(412.1), 'E7~r')
                self.assertFalse(p.complete)
                self.assertEqual(p.yellow(797.4), 'N06')
                self.assertTrue(p.complete)
                self.assertEqual(p.nav.at_node, 'N06')
                self.assertIsNone(p.nav.spur)
                self.assertNotIn(p.nav.where()['edge'], p.nav.allowed)
                with self.assertRaises(RuntimeError):
                    p.yellow(800.)
                self.assertFalse(p.complete)

    def test_out_of_order_duplicate_or_skipped_event_blocks_plan(self):
        events = ('red', 'split', 'merge', 'yellow')
        for i, expected in enumerate(events):
            for wrong in set(events) - {expected}:
                with self.subTest(expected=expected, wrong=wrong):
                    p = east_plan.EastPlan(self.cfg)
                    for j in range(i):
                        getattr(p, events[j])(j * 50.)
                    with self.assertRaises(RuntimeError):
                        getattr(p, wrong)(i * 50.)
                    with self.assertRaisesRegex(RuntimeError, 'blocked'):
                        getattr(p, expected)(i * 50.)
                    self.assertFalse(p.complete)

    def test_bad_distance_or_nonadvancing_merge(self):
        for value in (None, True, '1', float('nan'), float('inf'), -1.):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                east_plan.EastPlan(self.cfg).red(value)
        self.plan.red(12.)
        with self.assertRaises(RuntimeError):
            self.plan.split(11.)
        p = east_plan.EastPlan(self.cfg)
        p.red(0.)
        p.split(20.)
        with self.assertRaises(RuntimeError):
            p.merge(20.)

    def test_never_force_right_over_team_choice(self):
        self.plan.red(0.)
        # At this distance the team policy interprets the split as a shelf.
        with self.assertRaisesRegex(RuntimeError, 'J07'):
            self.plan.split(190.)
        self.assertTrue(self.plan.blocked)
        self.assertEqual(self.plan.nav.where()['edge'], 'E9~r')

    def test_relocalization_spur_and_changed_map_are_rejected(self):
        for key, value in (('relocalized', 1), ('spur', {'state': 'armed'})):
            p = east_plan.EastPlan(self.cfg)
            setattr(p.nav, key, value)
            with self.assertRaises(RuntimeError):
                p.red(0.)
        graph = self.plan.nav.m
        graph.edges['E8~r']['spur'] = True
        with patch.object(east_plan.NavMap, 'load', return_value=graph), self.assertRaises(RuntimeError):
            east_plan.EastPlan(self.cfg)
        self.cfg['robot']['id'] = 'physical-1'
        with self.assertRaises(RuntimeError):
            east_plan.EastPlan(self.cfg)


if __name__ == '__main__':
    unittest.main()
