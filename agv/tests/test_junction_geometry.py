"""Recorded scan line regressions. No camera, motors or motion model."""
import unittest
from unittest.mock import Mock

from agv.linecam import Analysis, DEFAULT_CONFIG, JunctionTracker
from agv.runner import ExploreRunner
from agv.topo import Explorer


def scan(rows, mirror=False, width=32):
    a = Analysis()
    a.w, a.h, a.ctrl_idx = 320, 240, 4
    for i, xs in enumerate(rows):
        xs = sorted(319-x for x in xs) if mirror else list(xs)
        a.rows.append((i, xs))
        a.widths.append([width] * len(xs))
    return a


def pair(gap, change, mirror=False):
    rows = [[144, 144 + gap + change*(4-i)] for i in range(8)]
    if change > 0:
        rows[-1] = [144+gap/2.]
    a = scan(rows, mirror)
    if change > 0:
        a.widths[-1] = [gap+20]
    return a


def plain():
    return scan([[144]]*8)


class TestMappingEvidence(unittest.TestCase):
    def tracker(self, policy):
        return ExploreRunner(DEFAULT_CONFIG, Mock(), mode="drive", explorer=policy)

    def test_mapping_requires_post_confirmation_evidence_for_a_wide_merge(self):
        # A lateral fragment approaches the line but disappears while still
        # far away. Its first three samples only established a pair.
        for mirror in (False, True):
            for gaps, expected in [((151, 130, 95, 94), []),
                                   ((151, 142, 134, 122, 110, 102, 95), ['merge'])]:
                j = self.tracker(Explorer()).junc
                frames = [plain()] + [pair(g, -6, mirror) for g in gaps] + [plain()] * 3
                self.assertEqual([e['type'] for a in frames for e in j.update(a)], expected)

    def test_mapping_preserves_the_tracked_edge_of_a_transverse_band(self):
        for mirror in (False, True):
            flip = lambda x: 319 - x if mirror else x
            a = scan([[]] * 8)
            a.raw = [[] for _ in a.rows]
            a.raw[a.ctrl_idx] = [tuple(sorted((flip(0), flip(194))))]
            a.stem = (a.ctrl_idx - 2, tuple(sorted((flip(157), flip(193)))))
            for policy, expected in [(Explorer(), 172), (object(), 175)]:
                f = self.tracker(policy).follow
                f.last_x, f.missed = flip(172), 0
                self.assertEqual(f.target(a, lw=44), flip(expected))
            # An actual gap still needs the longitudinal recovery.
            a.raw[a.ctrl_idx] = []
            f = self.tracker(Explorer()).follow
            f.last_x, f.missed = flip(172), 0
            self.assertEqual(f.target(a, lw=44), flip(175))


class TestJunctionGeometry(unittest.TestCase):
    def setUp(self):
        self.j = JunctionTracker(DEFAULT_CONFIG)
        self.j.update(plain())

    def feed(self, images):
        return [ev['type'] for frame in images for ev in self.j.update(frame)]

    def test_026_diverging_tracks_despite_underestimated_width(self):
        # #2319, #2320, #2321: measured control-row centers and row gaps.
        gaps = [[74, 68, 63, 58, 54], [76, 70, 65, 60, 55], [83, 78, 71, 67, 62]]
        for mirror in (False, True):
            j = JunctionTracker(DEFAULT_CONFIG)
            j.lw = 13.5
            for idx,(x,ds) in enumerate(zip([144,144,142],gaps)):
                view = scan([[x,x+d] for d in ds]+[[x+27]], mirror, 39)
                view.widths[-1] = [91]
                j.update(view)
                self.assertEqual(j.in_split, idx == 2)
            self.assertTrue(j.just_changed)

    def test_019_one_curve_fragment_has_no_branch_or_merge(self):
        seq = [scan([[95],[94],[95],[93,116],[96,123],[114],[118]], width=16)]*4
        self.assertEqual(self.feed(seq+[plain()]*3), [])

    def test_narrow_incoming_pair_is_only_a_merge(self):
        self.assertEqual(self.feed([pair(g,-4) for g in (47,44,41,38,35)]+[plain()]*3),
                         ['merge'])

    def test_missing_row_breaks_confirmation(self):
        self.feed([pair(37,5), pair(41,5), scan([[]]*8), pair(45,5)])
        self.assertFalse(self.j.in_split)

    def test_late_evidence_commits_once_and_disappearing_arm_is_not_merge(self):
        self.feed([pair(110,0)]*3)
        self.assertFalse(self.j.in_split)
        starts = []
        events = []
        for gap in [111,116,121,126,134,144,154]:
            events += self.feed([pair(gap,5)])
            if self.j.just_changed and self.j.in_split:
                starts.append(gap)
        # The outgoing arm leaves the frame and one strip breaks into two.
        events += self.feed([scan([[144]]*4+[[134,161]]+[[144]]*3)] + [plain()]*3)
        self.assertEqual(len(starts), 1)
        self.assertEqual(events, ['split'])

    def test_split_then_genuine_convergence_reports_both(self):
        images = [pair(g,5) for g in (44,50,56,62,68)]
        images += [pair(g,-5) for g in (65,60,55,50,45,40)]
        self.assertEqual(self.feed(images+[plain()]*3), ['split','merge'])

    def test_parallel_and_isolated_pieces_are_not_junctions(self):
        self.assertEqual(self.feed([pair(39,0)]*6+[plain()]*3), [])
        self.assertEqual(self.feed([scan([[144]]*4+[[144,144+g]]+[[144]]*3)
                                    for g in (32,37,43,46)]+[plain()]*3), [])

    def test_unattached_shadow_is_not_a_branch_even_if_it_moves(self):
        images = [scan([[30+i, 146+j] for i in range(8)]) for j in range(8)]
        self.assertEqual(self.feed(images+[plain()]*3), [])

    def test_unrelated_third_strip_must_not_complete_confirmation(self):
        images = [pair(g, 5) for g in (44, 49, 55)]
        images[1].rows[4][1].append(279)
        images[1].widths[4].append(8)
        self.assertEqual(self.feed(images+[plain()]*3), [])

    def test_merge_gap_record_survives_brief_loss_of_the_other_line(self):
        self.feed([pair(g, -6) for g in (151,142,134,122,110,102,95)])
        self.assertEqual(self.feed([plain(),pair(94,-6)]+[plain()]*3), ['merge'])

    def test_reset_clears_the_previous_encounter_but_keeps_tape_width(self):
        self.feed([pair(g,4) for g in (44,48,52,56,60)])
        width = self.j.lw
        self.j.reset()
        self.assertEqual(self.j.lw, width)
        self.assertFalse(self.j.active)
        self.assertIsNone(self.j.last_onset)
        self.assertEqual(self.feed([plain()]*3), [])
