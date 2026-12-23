"""Classify recorded junction observations without starting a drive loop."""
import os
import unittest
from types import SimpleNamespace

from agv.nav import NavMap, Navigator
from agv.nav.navigator import Hyp
from agv.runner import ExploreRunner


class PatchTeeTests(unittest.TestCase):
    def setUp(self):
        self.m = NavMap.load(os.path.join(os.path.dirname(__file__), '..', '..', 'maps',
                                          'mat_ssafy_v3.json'))
        self.path = ['D07', 'N07', 'N01', 'J02', 'J07', 'N03', 'N02']
        self.r = ExploreRunner.__new__(ExploreRunner)
        self.r.mode, self.r.state = 'drive', 'follow'
        self.r.finished = False
        self.r.choice = self.r.v_plan = self.r.crossing = self.r.pending = None
        self.r._stop_req = self.r.split_as_tee = None
        self.r.patch = SimpleNamespace(active='orange')
        self.r.tee = SimpleNamespace(_side_seen='left')
        self.r.junc = SimpleNamespace(last_onset={'slanted': 'left'}, state='two')
        self.r.cfg = {'patch': {'off_frac': .06}}
        self.an = SimpleNamespace(patch_fracs={'orange': .60365})
        self.locate(self.path, 2, 'E1', 'E12')

    def locate(self, path, index, edge, came):
        nav = self.r.ex = Navigator(self.m, hold_at_end=True)
        nav.set_route(path)
        nav._route_pos = index
        nav.hyps = [Hyp(edge, 1974.5, 0., path[index], came)]

    def test_019_coloured_tee_does_not_consume_next_branch(self):
        r = self.r
        self.assertEqual(r._patch_tee_side(self.an, {'side': 'left'}), 'left')
        self.assertEqual(r._patch_tee_side(self.an, None), 'left')
        r.split_onset = (0.5, 2103.1)
        r._passing_tee = ('left', False)
        self.assertEqual(r._resolve_patch_tee([], {'side': 'left'}), [])
        r.junc.state = 'one'
        pair = [{'type': 'split'}, {'type': 'merge'}]
        self.assertEqual(r._resolve_patch_tee(pair, None), [])
        self.assertIsNone(r._passing_tee)
        self.assertIsNone(r.split_onset)
        self.assertIsNone(r.choice)
        self.assertEqual(r.ex._route_pos, 2)
        r.patch.active = None
        self.assertIsNone(r._patch_tee_side(self.an, None))
        self.assertEqual(r.ex.choose_split(3180.1), 'right')

    def test_unconfirmed_side_cannot_discard_a_split(self):
        r = self.r
        r._passing_tee = ('left', False)
        r.junc.state = 'one'
        pair = [{'type': 'split'}, {'type': 'merge'}]
        self.assertEqual(r._resolve_patch_tee(pair, None), pair)
        self.assertIsNone(r._passing_tee)

    def test_lost_tee_candidate_restores_route_choice_while_lines_still_diverge(self):
        r = self.r
        r.junc.in_split = True
        r._passing_tee = ('left', False)
        r.tee._side_seen = None
        r.split_onset = (7., 3064.1)
        r.ctrl_ahead = 116.
        r.t = 7.1
        r._resolve_patch_tee([], None)
        self.assertIsNone(r._passing_tee)
        self.assertEqual(r.choice, 'right')
        self.assertEqual(r.junc.last_onset['route_side'], 'right')

    def test_needs_matching_patch_road_and_branch(self):
        r = self.r
        self.assertIsNone(r._patch_tee_side(self.an, {'side': 'right'}))
        self.assertIsNone(r._patch_tee_side(SimpleNamespace(patch_fracs={}), {'side': 'left'}))
        r.tee._side_seen = None
        self.assertIsNone(r._patch_tee_side(self.an, None))
        r.patch.active = 'purple'
        self.assertIsNone(r._patch_tee_side(SimpleNamespace(patch_fracs={'purple': .6}), {'side': 'left'}))

    def test_spur_target_and_preselected_exit_keep_their_original_policy(self):
        self.r.choice = 'left'
        self.assertIsNone(self.r._patch_tee_side(self.an, {'side': 'left'}))
        self.r.choice = None
        self.locate(['N07', 'N01', 'D01'], 1, 'E1', 'E12')
        self.assertIsNone(self.r._patch_tee_side(self.an, {'side': 'left'}))

    def test_reverse_spur_and_reverse_split_at_patch_are_distinct(self):
        self.locate(['N01', 'N07', 'N02'], 0, 'E12~r', 'E1~r')
        self.assertEqual(self.r._patch_tee_side(self.an, {'side': 'right'}), 'right')
        self.locate(['N04', 'J03', 'J02', 'N01'], 0, 'E3~r', 'E4~r')
        self.r.patch.active = 'purple'
        self.assertEqual(self.m.spur_side_at('N04', self.m.dir('E3~r')), 'right')
        self.assertIsNone(self.r._patch_tee_side(SimpleNamespace(patch_fracs={'purple': .6}),
                                                 {'side': 'right'}))
