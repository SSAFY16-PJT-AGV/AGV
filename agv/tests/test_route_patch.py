"""Expected colours can corroborate a muted patch, never replace a camera fix."""
import unittest
from copy import deepcopy
from pathlib import Path

import cv2
import numpy as np

from agv.linecam import Analysis, DEFAULT_CONFIG, PatchTracker, analyze
from agv.nav import NavMap, Navigator
from agv.nav.navigator import Hyp
from agv.tee_passage import observe
from agv.tests.test_tee_passage import sample


def field(hue=66, start=3, width=52, rival=False, anchor=True):
    hsv = np.full((60, 100, 3), (0, 0, 170), np.uint8)
    hsv[:, start:start+width] = (hue, 68, 140)
    if anchor:
        hsv[:, start:start+11, 1] = 120
    if rival:
        hsv[:, -11:] = (110, 160, 180)
    a = Analysis()
    a.patch_roi = tuple(hsv[:, :, k] for k in range(3))
    a.patch_fracs = {'green': .11 if anchor else 0., 'blue': .11 if rival else 0.}
    return a


class RoutePatchTest(unittest.TestCase):
    def test_next_patch_must_be_on_a_known_released_edge(self):
        m = NavMap.load(str(Path(__file__).resolve().parents[2]/'maps/mat_ssafy_v3.json'))
        checked = set()
        for eid, edge in m.edges.items():
            u, v = edge['from'], edge['to']
            if m.kind(v) != 'patch' or edge.get('spur') or m.nodes[v]['crossing']:
                continue
            nav = Navigator(m)
            nav.route, nav._target_i, nav.allowed = [u, v], 1, {eid}
            self.assertIsNone(nav.expected_patch())
            nav.hyps = [Hyp(eid, 0, 0, u, None)]
            self.assertEqual(nav.expected_patch()[-1], m.nodes[v]['color'])
            checked.add(m.nodes[v]['color'])
            nav._target_i = 0
            self.assertIsNone(nav.expected_patch())
            nav._target_i, nav.allowed = 1, set()
            self.assertIsNone(nav.expected_patch())
            nav.allowed = {eid}
            nav.hyps.append(Hyp(next(k for k in m.edges if k != eid), 0, 0, u, None))
            self.assertIsNone(nav.expected_patch())
        self.assertEqual(checked, set(m.by_color))

    def test_muted_entry_needs_same_visit_and_three_overlapping_frames(self):
        tracker = PatchTracker(DEFAULT_CONFIG)
        a, b, c = field(), field(start=5), field(start=7)
        key = ('edge', 'green')
        for frame, visit in ((a, None), (a, key), (b, key), (c, ('other', 'green')),
                             (a, key), (b, key)):
            self.assertIsNone(tracker.update(frame, visit))
        self.assertEqual(tracker.update(c, key), 'green')
        self.assertTrue(tracker.supports_active(c))
        self.assertEqual(c.patch_fracs['green'], .11)
        for _ in range(6):
            self.assertIsNone(tracker.update(c, key))

    def test_wrong_hue_rival_gaps_neutral_and_scattered_pixels_cannot_vote(self):
        key = ('edge', 'green')
        noise = field()
        for channel in noise.patch_roi:
            channel[:] = channel[:, (np.arange(100)*53) % 100]
        for examples in ([field(110)], [field(rival=True)], [field(anchor=False)],
                         [field(width=15)], [noise], [field(), field(start=48)],
                         [field(), field(), Analysis()]):
            t = PatchTracker(DEFAULT_CONFIG)
            for a in examples*4:
                self.assertIsNone(t.update(a, key))
            self.assertIsNone(t.active)

    def test_strong_unexpected_colour_still_reaches_navigation(self):
        t = PatchTracker(DEFAULT_CONFIG)
        key = ('edge', 'green')
        for _ in range(2):
            self.assertIsNone(t.update(field(), key))
        a = field(110)
        a.patch_fracs = {'blue': .41}
        self.assertEqual([t.update(a, key) for _ in range(3)], [None, None, 'blue'])

    def test_isolated_dots_cannot_outvote_an_unlabelled_colour(self):
        a = field()
        h, s, v = a.patch_roi
        # 11% solid green, 5% isolated green, 14% strong unlabelled colour.
        for col in range(60, 70, 2):
            h[:, col], s[:, col] = 66, 120
        h[:, -14:], s[:, -14:] = 102, 120
        a.patch_fracs['green'] = .16
        t = PatchTracker(DEFAULT_CONFIG)
        for _ in range(4):
            self.assertIsNone(t.update(a, ('edge', 'green')))

    def test_brightness_changes_do_not_restart_the_same_visit(self):
        dim, clear = field(), field()
        clear.patch_roi[1][:, 3:55] = 120
        clear.patch_fracs = {'green': .52}
        for seq in ((dim, clear, dim), (clear, dim, clear), (clear, clear, clear)):
            t = PatchTracker(DEFAULT_CONFIG)
            self.assertEqual([t.update(a, ('edge', 'green')) for a in seq],
                             [None, None, 'green'])
            self.assertEqual(t._mapped_entry, dim in seq)

    def test_gap_discards_votes_but_keeps_a_confirmed_visit(self):
        t = PatchTracker(DEFAULT_CONFIG)
        def vote():
            return t.update(field(), ('edge', 'green'))
        self.assertEqual([vote(), vote()], [None, None])
        t.interrupt()
        self.assertEqual([vote(), vote(), vote()], [None, None, 'green'])
        t.interrupt()
        self.assertEqual(t.active, 'green')

    def test_renamed_wrapped_hue_and_pivot_reset(self):
        cfg = deepcopy(DEFAULT_CONFIG)
        cfg['patch']['colors'] = {'wrap': [[177, 179], [0, 7]]}
        t = PatchTracker(cfg)
        def run(hue):
            a = field(hue)
            a.patch_fracs = {'wrap': .11}
            return t.update(a, ('next', 'wrap'))
        self.assertEqual([run(179), run(0)], [None, None])
        t.seed(None)
        self.assertEqual([run(179), run(0), run(1)], [None, None, 'wrap'])

    def test_current_print_cannot_hide_an_opposite_arm_or_bypass_geometry(self):
        for side in ('left', 'right'):
            for defect in (None, 'cross', 'dark_cross', 'break', 'no_tip', 'stem',
                           'missing_bottom', 'different', 'duplicate'):
                with self.subTest(side=side, defect=defect):
                    t = PatchTracker(DEFAULT_CONFIG)
                    for _ in range(3):
                        t.update(field(), ('edge', 'green'))
                    visit, prior, hits = {'side': side}, None, []
                    for i, shift in enumerate((0, 6, 10, 18, 22)):
                        hsv = cv2.cvtColor(sample(shift, side, defect=defect),
                                           cv2.COLOR_BGR2HSV)
                        # Below the shoulder probes, the printed floor is
                        # muted. Both the tip and the upper area remain real.
                        roi = hsv[132:]
                        roi[:, :, 1][roi[:, :, 0] == 60] = 68
                        a = analyze(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR), DEFAULT_CONFIG)
                        mask = t.approach_region(a)
                        self.assertIsNotNone(mask)
                        prior, hit = observe(a, DEFAULT_CONFIG, visit, 'green',
                                             180 if side == 'left' else 139,
                                             .05*i, 5.*i, prior, printed=mask)
                        if hit:
                            hits.append(hit)
                    self.assertEqual(len(hits), int(defect is None))
                    t.seed('green')
                    self.assertIsNone(t.approach_region(a))
