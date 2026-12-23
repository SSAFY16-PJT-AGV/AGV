"""In-memory observations for the team Navigator. No hardware or network."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from agv import robotcfg
from agv.nav import NavMap, Navigator
from agv.tools import drive_02
from field02 import return_plan as plan


class TestReturnPlan(unittest.TestCase):
    def setUp(self):
        self.cfg = robotcfg.resolve(robot='physical-2').cfg
        self.graph = NavMap.load(drive_02.MAP)

    def test_westward_forward_route_and_no_fabricated_start(self):
        before = deepcopy(self.cfg)
        nav = plan.make_navigator(self.cfg)
        self.assertIsInstance(nav, Navigator)
        self.assertEqual(self.cfg, before)
        self.assertEqual(nav.route, ['N03', 'N02', 'N07', 'N01', 'J02',
                                     'J03', 'N04', 'N05', 'N08', 'N06'])
        self.assertEqual(plan.validate_map(nav.m), 3647.3)
        self.assertEqual(nav.where(), dict(last_node=None, next_node='N02',
                                          edge='E10', dir='fwd', candidates=1, known=False))
        self.assertEqual(nav.n_obs, 0)
        self.assertIsNone(nav.pop_stop())
        self.assertEqual(nav.m.best_next('E9', 'N06')[:2], ('E9~r', True))
        self.assertEqual(nav.m.best_next('E9', 'N06', nav.allowed)[:2], ('E10', False))
        self.assertNotIn('E13', nav.allowed)

    def test_reject_changed_map(self):
        for key, field, value in [('E11', 'dir', 'r'), ('E6', 'to', 'D06'),
                                  ('E3', 'len', 90.), ('E1', 'spur', True)]:
            graph = deepcopy(self.graph)
            graph.edges[key][field] = value
            with self.subTest(edge=key), self.assertRaises(RuntimeError):
                plan.make_navigator(self.cfg, graph)
        for change in ('color', 'split', 'map'):
            graph = deepcopy(self.graph)
            if change == 'color':
                graph.nodes['N08']['color'] = 'blue'
            elif change == 'split':
                graph.nodes['J02']['branches']['left'] = 'E13'
            else:
                graph.version = 1
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                plan.validate_map(graph)

    def test_wrong_profile_or_disabled_stop(self):
        for section, key, value in [('robot', 'id', 'physical-1'),
                                    ('patch', 'stop_on_exit', False),
                                    ('patch', 'exit_offset_mm', 0)]:
            cfg = deepcopy(self.cfg)
            cfg[section][key] = value
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                plan.make_navigator(cfg, self.graph)

    def test_team_observations_with_overlapping_merge_and_patch(self):
        for merge in ('before', 'after', 'hidden'):
            with self.subTest(merge=merge):
                self.trace_route(merge)

    def trace_route(self, merge):
        nav = plan.make_navigator(self.cfg, self.graph)
        progress = plan.ReturnProgress()
        self.assertEqual(progress.check(nav), 'E10')
        pos = 0.
        for edge in plan.EDGES_06:
            self.assertFalse(progress.complete)
            self.assertIsNone(nav.pop_stop())
            dest = self.graph.edges[edge]['to']
            pos += self.graph.edges[edge]['len']
            if dest == 'J02':
                side = nav.choose_split(pos)
                self.assertEqual(side, 'left')
                nav.on_split(side, pos)
                progress.observe_event(dict(type='split', choice=side, cmd=side))
            elif dest == 'J03':
                if merge == 'before':
                    nav.on_merge(pos)
                    progress.observe('merge')
            else:
                color = self.graph.nodes[dest]['color']
                nav.on_patch(color, pos)
                progress.observe_event(dict(type='patch', color=color))
                if dest == 'N04' and merge == 'after':
                    nav.on_merge(pos)
                    progress.observe('merge')
                if dest == 'N02':
                    nav.on_tee(pos + 75., side='left')
                    progress.observe_event(dict(type='tee', side='left'))
            progress.check(nav)
        self.assertTrue(progress.complete)
        self.assertEqual(progress.check(nav), 'E7')
        self.assertIsNone(nav.spur)
        stop = nav.pop_stop()
        self.assertEqual((stop['reason'], stop['node']), ('nav_arrived', 'N06'))
        self.assertAlmostEqual(stop['pos'] - pos, 75.)
        self.assertIsNone(nav.pop_stop())
        # The visual stop may still fail after all colours have been observed.
        # Retaining the E7 map label alone must not preserve completion.
        nav.at_node = None
        with self.assertRaises(RuntimeError):
            progress.check(nav)
        self.assertFalse(progress.complete)

    def test_reject_skips_duplicates_reverse_and_false_split(self):
        for bad in [dict(type='patch', color='purple'), dict(type='patch', color='yellow'),
                    dict(type='patch', color='orange'), dict(type='merge'),
                    dict(type='split', choice='right'), dict(type='cross'),
                    dict(type='split', choice='left', cmd='right'),
                    dict(type='tee', side='right')]:
            p = plan.ReturnProgress()
            for color in ('blue', 'pink', 'orange'):
                p.observe('patch', color)
            with self.subTest(event=bad), self.assertRaises(RuntimeError):
                p.observe_event(bad)
            self.assertFalse(p.complete)
            with self.assertRaises(RuntimeError):
                p.observe('split', choice='left')

    def test_map_matching_cannot_skip_a_missing_event(self):
        nav = plan.make_navigator(self.cfg, self.graph)
        nav.on_patch('blue', 300.)
        self.assertEqual(plan.check_route(nav), 'E11')
        with self.assertRaises(RuntimeError):
            plan.ReturnProgress().check(nav)

    def test_reject_route_mutation_ambiguity_or_relocalization(self):
        nav = plan.make_navigator(self.cfg, self.graph)
        for change in (dict(edge='E10~r'), dict(dir='rev'), dict(candidates=2),
                       dict(next_node='N07'), dict(last_node='N03')):
            with patch.object(nav, 'where', return_value=dict(nav.where(), **change)), \
                    self.subTest(change=change), self.assertRaises(RuntimeError):
                plan.check_route(nav)
        for field, value in [('route', list(reversed(nav.route))), ('target', None),
                             ('relocalized', 1), ('spur', {'state': 'entering'})]:
            with patch.object(nav, field, value), self.subTest(field=field), \
                    self.assertRaises(RuntimeError):
                plan.check_route(nav)


if __name__ == '__main__':
    unittest.main()
