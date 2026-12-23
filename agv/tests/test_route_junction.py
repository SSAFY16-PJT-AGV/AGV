"""Drive the route recognizer with scan rows from a recorded approach."""
import unittest
from unittest.mock import Mock

from agv.linecam import DEFAULT_CONFIG, JunctionTracker, MappingJunctionTracker
from agv.runner import ExploreRunner
from agv.tests.test_junction_geometry import scan
from agv.topo import Explorer


class RouteJunctionTests(unittest.TestCase):
    def test_approaching_tip_with_a_bad_width_estimate(self):
        # 042, 823–825. One arm extends down from the far rows. The last
        # estimated tape width was 12 px but the continuing track is 38 px.
        for mirror in (False, True):
            j = JunctionTracker(DEFAULT_CONFIG)
            j.lw = 12
            for i, (far, near, tip) in enumerate(((128, 112.5, 11), (135, 116.5, 13),
                                                   (135.5, 117, 15))):
                a = scan([[155 + k, 155 + k + far + k * (near - far) / 4] for k in range(5)]
                         + [[161], [160]], mirror, 38)
                a.widths[4] = [tip, 38] if mirror else [38, tip]
                j.update(a)
                self.assertEqual(j.in_split, i == 2)

    def test_oblique_side_bar_on_a_patch_is_not_an_unrooted_fork(self):
        # An angled view across a patch shows two divergent strokes but no
        # common stem. A different patch label must not change this result.
        for label in ('a', 'b'):
            for mirror in (False, True):
                j = JunctionTracker(DEFAULT_CONFIG)
                j.lw = 48
                for left, right, width in ((51, 123, 25), (49, 127, 29), (47, 130, 37)):
                    a = scan([[left - i * 5, right + i * 9] for i in range(4, -1, -1)],
                             mirror, 38)
                    a.widths[4] = [width, 38] if mirror else [38, width]
                    a.patch_fracs = {label: .42}
                    j.update(a)
                    self.assertFalse(j.in_split)

    def test_two_unrelated_pairs_cannot_confirm_a_fork(self):
        # Each frame contains a convincing opening, but there is no common
        # track between the middle pair and its neighbours.
        for mirror in (False, True):
            route = JunctionTracker(DEFAULT_CONFIG)
            route.lw = 40
            for x, gap, width in ((70, 69, 9), (154, 73, 14), (70, 78, 19)):
                frame = scan([[x, x + gap + 5 * k] for k in range(4, -1, -1)], mirror, 40)
                frame.widths[4] = [width, 40] if mirror else [40, width]
                route.update(frame)
                self.assertFalse(route.in_split)

    def test_side_fragment_does_not_create_an_opening_on_a_curve(self):
        # A widening crack in a single strip has no second stripe up ahead.
        route = JunctionTracker(DEFAULT_CONFIG)
        route.lw = 40
        for gap in (28, 33, 36, 41):
            frame = scan([[100], [107], [114], [121], [128, 128 + gap]], width=18)
            route.update(frame)
            self.assertFalse(route.in_split)

    def test_transient_pair_after_a_merge_cannot_reuse_its_last_gap(self):
        route = JunctionTracker(DEFAULT_CONFIG)
        route.lw = 40
        for gap in (115, 106, 95, 82, 69, 56, 47):
            route.update(scan([[140, 140 + gap - k * 6] for k in range(4, -1, -1)], width=40))
        plain = scan([[140]] * 5, width=40)
        first = [e['type'] for _ in range(3) for e in route.update(plain)]
        self.assertEqual(first, ['merge'])
        unrelated = scan([[100, 252]] * 5, width=40)
        second = [e['type'] for a in [unrelated] * 3 + [plain] * 3 for e in route.update(a)]
        self.assertEqual(second, [])

    def test_opening_at_bottom_of_view_without_a_visible_stem(self):
        # Physical drive 050, frames 1393–1395. The junction's common stem
        # falls below the image. Keep the control row and four rows above it.
        views = (
            ([(166, 280.5), (166.5, 272.5), (166.5, 266), (166, 266), (165.5, 264.5)], 8),
            ([(165, 283), (165.5, 274.5), (165.5, 268), (165, 263.5), (164.5, 266.5)], 14),
            ([(165, 285.5), (164.5, 277), (165, 270), (164.5, 265.5), (164.5, 268.5)], 18),
        )
        for mirror in (False, True):
            with self.subTest(mirror=mirror):
                route = ExploreRunner(DEFAULT_CONFIG, Mock(), explorer=object()).junc
                mapping = ExploreRunner(DEFAULT_CONFIG, Mock(), explorer=Explorer()).junc
                self.assertIs(type(route), JunctionTracker)
                self.assertIs(type(mapping), MappingJunctionTracker)
                route.lw = mapping.lw = 41.6
                for i, (rows, width) in enumerate(views):
                    frame = scan(rows, mirror=mirror, width=40)
                    frame.widths[frame.ctrl_idx] = [width, 40] if mirror else [40, width]
                    route.update(frame)
                    mapping.update(frame)
                    self.assertEqual(route.just_changed and route.in_split, i == 2)
                    self.assertFalse(mapping.in_split)
                self.assertEqual(route.last_onset['slanted'], 'left' if mirror else 'right')
                self.assertEqual(route.last_onset['trend'], 5.)

    def test_converging_tracks_report_one_merge_and_no_turn(self):
        # Control-row centers from the same recording, frames 1527–1552.
        centers = (
            (168, 313), (169.5, 310.5), (169.5, 309), (168.5, 306), (165.5, 299.5),
            (166.5, 297.5), (168.5, 293), (168, 288), (168, 282), (168, 280.5),
            (166, 271.5), (165.5, 267), (167, 263.5), (168.5, 259), (169, 251.5),
            (169, 249.5), (169, 243), (168.5, 240), (167.5, 236), (168, 229),
            (168.5, 226.5), (168.5, 223), (169, 219.5), (191.5,), (191,), (188.5,),
        )
        for mirror in (False, True):
            with self.subTest(mirror=mirror):
                route = JunctionTracker(DEFAULT_CONFIG)
                route.lw = 43
                events = []
                for i, row in enumerate(centers, 1527):
                    frame = scan([[]] * 4 + [row], mirror=mirror, width=43)
                    events.extend((i, e['type'], e['side']) for e in route.update(frame))
                    self.assertFalse(route.in_split)
                self.assertEqual(events, [(1552, 'merge', 'right' if mirror else 'left')])
