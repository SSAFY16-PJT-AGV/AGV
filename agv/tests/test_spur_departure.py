"""Invariants of the spur-end handoff. No device access."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np

from agv.nav import NavMap
from agv.robotcfg import resolve
from agv.runner import ExploreRunner
from agv.spur_start import SpurNavigator


class DepartureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = os.path.join(os.path.dirname(__file__), '..', '..')
        cls.m = NavMap.load(os.path.join(root, 'maps', 'mat_ssafy_v3.json'))
        cls.cfg = resolve(robot='physical-1').cfg

    def begin(self, start='D08', exit_index=0):
        self.nav = SpurNavigator(self.m, start)
        self.d = self.nav.departure
        edge = self.m.out[self.d.parent][exit_index]
        self.route = [start, self.d.parent, self.m.edges[edge]['to']]
        self.nav.set_route(self.route)
        self.r = ExploreRunner(self.cfg, Mock(), explorer=self.nav, speed_mm_s=150)
        self.r.follow.last_x = 141.
        self.d.width = 40.
        self.d.phase = 'approach'
        self.d._track((6, 8), .05, 1.)
        return edge

    def view(self, band=None, rows=()):
        raw = [[] for _ in range(14)]
        raw[10:10+len(rows)] = rows
        if band:
            for i in range(band[0], band[1]+1):
                raw[i] = [(0, 319)]
        return SimpleNamespace(ctrl_idx=10, w=320, raw=raw, raw_all=raw,
                               rows=[(i, [(l+h)/2. for l, h in runs]) for i, runs in enumerate(raw)],
                               widths=[[h-l+1 for l,h in runs] for runs in raw], v_max=80.,
                               patch_fracs={self.d.color: .5})

    def test_wing_is_not_a_stem_even_when_nearer_row_is_faint(self):
        self.begin()
        frame = self.view((6, 8), [[(72, 106), (178, 184)], [], [], [(129, 147)]])
        self.assertGreater(min(self.d.step(self.r, frame, .05)), 0)
        self.assertFalse(self.r.finished)
        self.assertEqual(self.r.follow.last_x, 138.)
        self.assertEqual(self.d.crossed, 0)

    def test_unseen_stem_waits_without_steering_or_counting_then_recovers(self):
        self.begin()
        blind = self.view((6, 8), [[(72, 106)]])
        self.assertEqual(self.d.step(self.r, blind, .05), (0, 0))
        self.assertFalse(self.r.finished)
        self.assertEqual(self.r.follow.last_x, 141.)
        self.assertGreater(min(self.d.step(self.r, self.view((7, 9), [[(121, 161)]]), .05)), 0)
        self.assertEqual(self.d.crossed, 0)
        for _ in range(30):
            self.d.step(self.r, self.view((7, 9)), .05)
            if self.r.finished:
                break
        self.assertTrue(self.r.finished)
        self.assertEqual(self.r.state, 'follow')

    def test_crossing_requires_consecutive_measurements_before_offset(self):
        self.begin()
        self.d.step(self.r, self.view((7, 10)), .05)
        touch = self.view((9, 11))
        for _ in range(2):
            self.d.step(self.r, touch, .05)
        self.assertEqual(self.d.step(self.r, self.view(), .05), (0, 0))
        self.assertIsNone(self.d.pivot_at)
        anchor = self.r.odo
        for _ in range(3):
            self.d.step(self.r, touch, .05)
        self.assertEqual(self.d.phase, 'offset')
        self.assertEqual(self.d.pivot_at, anchor + self.r.ctrl_ahead)
        self.assertFalse(self.nav.hyps)

    def test_failed_route_replacement_cannot_mutate_departure(self):
        self.begin()
        self.d.phase = "ready"
        old = self.d.edge, self.d.side
        other = self.m.edges[self.m.out[self.d.parent][1]]['to']
        with self.assertRaises(ValueError):
            self.nav.set_route(self.route[:2] + [other, 'absent'])
        self.assertEqual((self.d.edge, self.d.side), old)

    def test_early_overlap_inhibits_steering_but_cannot_certify_crossing(self):
        self.begin()
        image = np.full((14, 320, 3), 70, dtype=np.uint8)
        frame = self.view((7, 9), [[(12, 120), (244, 285)]])
        frame.mat_v = 135
        v = self.cfg['follow']['base_speed']
        self.assertEqual(self.d.step(self.r, frame, .05, image), (v, v))
        self.assertEqual(self.d.crossed, 0)
        self.assertIsNone(self.d.pivot_at)
        for fill in ((255, 255, 255), (0, 0, 80)):
            image[10, 121:244] = fill
            self.assertEqual(self.d.step(self.r, frame, .05, image), (0, 0))

    def test_one_stem_only_and_no_start_on_missing_patch_or_disconnected_bar(self):
        for fault in ('patch', 'gap', 'two', 'none'):
            self.begin()
            self.d = self.nav.departure = type(self.d)(self.m, self.route[0])
            self.nav.set_route(self.route)
            frame = self.view((5, 6), [[(121, 161)]] * 4)
            for i in range(7, 10):
                frame.raw[i] = [(121, 161)]
            if fault == 'patch':
                frame.patch_fracs = {}
            elif fault == 'gap':
                frame.raw[7] = []
            elif fault == 'two':
                frame.rows[10][1].append(270.)
            self.assertEqual(self.d.step(self.r, frame, .05), (0, 0))
            self.assertFalse(self.r.finished)
            self.assertEqual(self.d.count, 1 if fault == 'none' else 0)
            if fault == 'none':
                self.assertEqual(self.d.step(self.r, frame, .05), (0, 0))
                self.assertGreater(min(self.d.step(self.r, frame, .05)), 0)
            else:
                for _ in range(20):
                    self.assertEqual(self.d.step(self.r, frame, .05), (0, 0))
                    if self.r.finished:
                        break
                self.assertTrue(self.r.finished)
                self.assertEqual(self.r.finish_reason, 'spur_start_alignment')
                self.assertEqual(self.r.odo, 0)

    def test_no_exit_report_on_bad_timing_revocation_or_unconfirmed_turn(self):
        for reason in ('dt', 'revoked', 'timeout'):
            self.begin()
            self.d._pivot(self.r)
            if reason == 'revoked':
                self.nav.allowed = set()
            if reason == 'timeout':
                self.r._piv['t'] = self.r.rc['pivot_timeout_s']
            dt = .25 if reason == 'dt' else .05
            self.assertEqual(self.r._step_pivot(self.view(), dt), (0, 0))
            self.assertTrue(self.r.finished)
            self.assertFalse(self.nav.hyps)
            self.assertIsNotNone(self.nav.departure)

    def test_all_map_exits_publish_only_after_longitudinal_reacquisition(self):
        from agv.linecam import analyze

        background = np.full((240, 320, 3), 200, np.uint8)
        blank = analyze(background, self.cfg)
        i = blank.ctrl_idx

        def stripe(first, last):
            image = background.copy()
            image[blank.rows[first][0]-5:blank.rows[last][0]+6, 140:181] = 40
            return analyze(image, self.cfg)

        shadows = [stripe(i, i), stripe(i, i+1)]
        tape = stripe(i-7, i+2)
        sides = set()
        for start in self.m.nodes:
            if self.m.kind(start) != 'spur_end':
                continue
            for idx in range(len(self.m.out[self.m.spur_parent(start)])):
                edge = self.begin(start, idx)
                self.d.step(self.r, self.view((7, 10)), .05)
                for _ in range(3):
                    self.d.step(self.r, self.view((9, 11)), .05)
                self.r.odo = self.d.pivot_at
                self.d.step(self.r, self.view(), .05)
                sides.add(self.d.side)
                self.assertEqual(self.r.state, 'pivot')
                self.assertFalse(self.nav.hyps)
                for _ in range(5):
                    self.r._step_pivot(blank, .1)
                for shadow in shadows:
                    for _ in range(2):
                        self.r._step_pivot(shadow, .05)
                    self.assertEqual(self.r.state, 'pivot')
                    self.assertFalse(self.nav.hyps)
                self.r._step_pivot(tape, .05)
                self.assertEqual(self.r.state, 'pivot')
                self.assertFalse(self.nav.hyps)
                self.r._step_pivot(tape, .05)
                self.assertEqual(self.r.state, 'follow')
                self.assertIsNone(self.nav.departure)
                self.assertEqual(self.nav.where()['edge'], edge)
        self.assertEqual(sides, {'left', 'right'})
