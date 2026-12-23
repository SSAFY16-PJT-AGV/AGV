"""Departure must confirm a fresh, uninterrupted view before the first command."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np

from agv.nav import NavMap
from agv.robotcfg import resolve
from agv.runner import ExploreRunner
from agv.spur_start import SpurNavigator


class AlignmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = os.path.join(os.path.dirname(__file__), '..', '..')
        cls.m = NavMap.load(os.path.join(root, 'maps', 'mat_ssafy_v3.json'))

    def setUp(self):
        self.cfg = resolve(robot='physical-1').cfg
        self.nav = SpurNavigator(self.m, 'D03')
        self.d = self.nav.departure
        self.route = [self.d.origin, self.d.parent, self.m.edges[self.m.out[self.d.parent][0]]['to']]
        self.nav.set_route(self.route)
        self.r = ExploreRunner(self.cfg, Mock(), explorer=self.nav, speed_mm_s=150)
        self.image = np.full((140, 320, 3), 200, np.uint8)
        self.image[30:60, :] = 80
        self.image[60:, 140:181] = 80

    def view(self, defect=None, direct=False, x=160):
        # A neutral centre between two dark wings needs the surface check.
        raw = [[] for _ in range(3)] + [[(0, 319)] if direct else
                                        [(0, 100), (220, 319)] for _ in range(3)]
        raw.extend([[(x-20, x+20)] for _ in range(8)])
        if defect == 'split':
            raw[11] = [(x-20, x+1), (x+9, x+20)]
        elif defect == 'clip':
            raw[6] = []
            raw[11] = [(x-20, x-6)]
        elif defect == 'two':
            raw[11] = [(120, 150), (180, 219)]
        elif defect == 'control':
            raw[10] = [(120, 150), (160, 190)]
        elif defect == 'bar':
            raw[3:6] = [[], [], []]
        mask = np.zeros(self.image.shape[:2], np.uint8)
        for j, runs in enumerate(raw):
            for a, b in runs:
                mask[10*j, a:b+1] = 255
        return SimpleNamespace(ctrl_idx=10, w=320, raw=raw, raw_all=raw,
                               rows=[(10*j, [(a+b)/2. for a,b in rr]) for j,rr in enumerate(raw)],
                               widths=[[b-a+1 for a,b in rr] for rr in raw],
                               patch_fracs={self.d.color: .6}, mat_v=150, line_mask=mask)

    def step(self, an, dt=.05):
        return self.d.step(self.r, an, dt, self.image)

    def idle(self, an, dt=.05):
        self.assertEqual(self.step(an, dt), (0, 0))
        self.assertEqual(self.r.odo, 0)
        self.assertFalse(self.r.finished)
        self.assertEqual(self.d.phase, 'ready')

    def confirm(self, good):
        for _ in range(self.cfg['junction']['confirm_frames'] - 1):
            self.idle(good)
        self.assertGreater(min(self.step(good)), 0)
        self.assertEqual(self.d.phase, 'approach')

    def test_split_never_votes_even_with_direct_bar(self):
        for direct in (False, True):
            with self.subTest(direct=direct):
                self.setUp()
                good = self.view(direct=direct)
                self.idle(good)
                self.idle(good)
                self.idle(self.view('split', direct))
                self.assertEqual(self.d.count, 0)
                self.assertIsNone(self.d.previous)
                self.confirm(good)

    def test_clipped_stem_resets_and_does_not_force_surface_tracking(self):
        self.idle(self.view())
        self.idle(self.view('clip', True))
        self.confirm(self.view(direct=True))
        self.assertEqual(self.d.band_source, 'direct')

    def test_direct_stem_can_have_a_small_fragment_beyond_a_clear_core(self):
        good = self.view(direct=True)
        good.raw[12] = [(140, 170), (177, 181)]
        self.confirm(good)

    def test_direct_connection_may_have_faint_but_continuous_tape(self):
        good = self.view(direct=True)
        good.raw[7:10] = [[], [], []]
        good.line_mask[70:100] = 0
        self.confirm(good)
        self.assertEqual(self.d.band_source, 'direct')

    def test_inter_row_break_cannot_be_bypassed_by_surface_fallback(self):
        for direct in (True, False):
            with self.subTest(direct=direct):
                self.setUp()
                frame = self.view(direct=direct)
                frame.raw[8] = []
                frame.line_mask[80] = 0
                self.image[83:88] = 235
                self.assertEqual(self.step(frame), (0, 0))
                self.assertTrue(self.r.finished)

    def test_surface_can_wait_on_a_continuous_clipped_edge_but_never_vote(self):
        frame = self.view('clip')
        frame.raw[12] = [(140, 155)]
        frame.raw[13] = [(140, 158)]
        for _ in range(4):
            self.idle(frame)
            self.assertEqual(self.d.count, 0)
        self.confirm(self.view())

    def test_disjoint_near_rows_and_a_gap_above_control_are_not_a_stem(self):
        for why in ('zigzag', 'gap'):
            with self.subTest(why=why):
                self.setUp()
                frame = self.view(direct=True)
                if why == 'zigzag':
                    frame.raw[11:] = [[(110, 141)], [(179, 210)], [(110, 141)]]
                else:
                    frame.raw[7:10] = [[], [], []]
                    frame.line_mask[70:100] = 0
                    self.image[65:100] = 200
                self.assertEqual(self.step(frame), (0, 0))
                self.assertTrue(self.r.finished)

    def test_persistent_defect_and_flicker_expire_including_last_good_frame(self):
        for pattern in ('bbbbb', 'bgbgg', 'ggbgg'):
            with self.subTest(pattern=pattern):
                self.setUp()
                self.cfg['follow']['lost_timeout_s'] = .25
                for j, entry in enumerate(pattern):
                    frame = self.view('split' if entry == 'b' else None)
                    self.assertEqual(self.step(frame), (0, 0))
                    self.assertEqual(self.r.finished, j == 4)
                    self.assertEqual(self.r.odo, 0)

    def test_conflicting_evidence_or_lost_authority_is_terminal_while_waiting(self):
        for why in ('control', 'two', 'color', 'absent', 'route', 'dt', 'bar', 'off_axis'):
            with self.subTest(why=why):
                self.setUp()
                self.idle(self.view('split'))
                an = self.view(why, direct=True, x=70 if why == 'off_axis' else 160)
                if why == 'color':
                    an.patch_fracs = {'other': .7}
                elif why == 'absent':
                    an.patch_fracs.clear()
                elif why == 'route':
                    self.nav.allowed = set()
                if why == 'bar':
                    self.image[:60] = 200
                self.assertEqual(self.step(an, .2 if why == 'dt' else .05), (0, 0))
                self.assertTrue(self.r.finished)

    def test_resume_and_exit_change_require_new_frames(self):
        for change in ('resume', 'exit'):
            with self.subTest(change=change):
                self.setUp()
                good = self.view(direct=True)
                self.idle(good)
                self.idle(good)
                if change == 'resume':
                    self.nav.resumed()
                else:
                    other = self.m.edges[self.m.out[self.d.parent][1]]['to']
                    self.nav.set_route(self.route[:2] + [other])
                self.confirm(good)

    def test_three_different_axes_do_not_form_one_confirmation(self):
        self.idle(self.view(direct=True, x=135))
        self.idle(self.view(direct=True, x=150))
        self.assertEqual(self.step(self.view(direct=True, x=165)), (0, 0))
        self.assertTrue(self.r.finished)
        self.assertEqual(self.r.odo, 0)
