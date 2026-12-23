"""Drive a fork with camera observations only. No devices or navigation stubs."""
import unittest

import numpy as np

from agv.linecam import DEFAULT_CONFIG as CFG, Follower, JunctionTracker, RouteFork, analyze
from agv.tests.test_through_tracking import frame
from agv.tests.test_junction_geometry import pair, plain


def branches(mirror=False, thin=False):
    runs = [[(128, 172), (185+5*(10-i), 238+5*(10-i))] for i in range(11)]
    if thin:
        runs[10][0] = (159, 171)
    return frame(runs + [[(144, 225)]] * 3, mirror)


class ForkContinuity(unittest.TestCase):
    def test_widening_edge_of_a_side_bar_does_not_steer_into_it(self):
        # A transverse arm widens only one boundary of the control stripe.
        # The other boundary and the three nearest rows still agree.
        for mirror, side in ((False, 'right'), (True, 'left')):
            f = Follower(CFG)
            f.last_x, f.missed = (158 if mirror else 161), 0
            before = [[(145, 171)]]*7 + [[(146, 319)]]*3 + [[(145, 177)]]*4
            wide = [[(145, 171)]]*8 + [[(145, 319)]]*2 + [[(144, 203)]] + [[(144, 176)]]*3
            after = [[(137, 166)]]*9 + [[(137, 319)]]*2 + [[(137, 171)]]*3
            for runs, want in ((before, 161), (wide, 160), (after, 151.5)):
                x = f.target(frame(runs, mirror), through_side=side, lw=32)
                self.assertIsNotNone(x)
                self.assertAlmostEqual(x, 319-want if mirror else want, delta=2)
    def test_split_seen_above_control_row_cannot_close_on_the_incoming_stem(self):
        from agv.tests.test_route_fork import opening
        j, fork = JunctionTracker(CFG), RouteFork(CFG)
        for t in range(8):
            a = opening(t)
            j.update(a)
            if fork.observe(a, j, ('visit', 'left'), 144):
                break
        self.assertTrue(j.in_split)
        # Two arms still open above the control row. Below the opening,
        # reflection leaves only the left edge of their common stem.
        a.rows[10] = (192, [125])
        a.widths[10] = [19]
        for _ in range(4):
            self.assertEqual(j.update(a), [])
            self.assertTrue(j.in_split)

    def test_unconnected_marks_cannot_replace_an_established_pair(self):
        j = JunctionTracker(CFG)
        for gap in (40, 44, 50):
            j.update(pair(gap, 5))
        j.last_onset['route_side'] = 'left'
        a = frame([[(205, 233), (255, 278)]]*14)
        j.update(a)
        view = RouteFork(CFG).steering(a, 'left', j)
        self.assertIsNone(Follower(CFG).target(view, 'left', lw=32))

    def test_linked_track_survives_a_narrow_control_row_on_either_side(self):
        for mirror, side in ((False, "left"), (True, "right")):
            fork, follow = RouteFork(CFG), Follower(CFG)
            for thin in (False, True, False, True):
                a = branches(mirror, thin)
                view = fork.steering(a, side)
                target = follow.target(view, side, lw=77)
                self.assertIsNotNone(target)
                self.assertAlmostEqual(target, 169 if mirror else 150, delta=3)

    def test_missing_selected_arm_cannot_steer_to_the_only_other_track(self):
        for mirror, side in ((False, "left"), (True, "right")):
            fork, follow = RouteFork(CFG), Follower(CFG)
            follow.target(fork.steering(branches(mirror), side), side, lw=77)
            wrong = frame([[(183, 236)]] * 14, mirror)
            self.assertIsNone(follow.target(fork.steering(wrong, side), side, lw=77))
            j = JunctionTracker(CFG)
            for gap in (40, 44, 50):
                j.update(pair(gap, 5, mirror))
            good = frame([[(145, 154)]] * 14, mirror)
            j.update(good)
            self.assertIsNotNone(follow.target(fork.steering(good, side, j), side, lw=77))

    def test_surviving_arm_decides_exit_even_after_opposite_steering(self):
        for mirror in (False, True):
            j = JunctionTracker(CFG)
            for gap in (40, 44, 50, 54, 60, 70):
                j.update(pair(gap, 5, mirror), tracked_x=107 if mirror else 212)
            self.assertTrue(j.in_split)
            line = plain()
            if mirror:
                line.rows = [(y, [175]) for y, _ in line.rows]
            events = [e for _ in range(3) for e in j.update(line)]
            self.assertEqual(events, [{"type": "split", "side": "right" if mirror else "left"}])

    def test_uneven_light_preserves_two_continuous_arms(self):
        # Near pixels on one tape cross the global cutoff together. The
        # contrast to the surrounding floor and the stripe edges stay intact.
        fork = RouteFork(CFG)
        for v in (88, 96, 97, 100, 105):
            img = np.full((240, 320, 3), 177, np.uint8)
            img[:, 125:173] = 68
            img[150:, 125:173] = v
            img[:, 202:254] = 75
            a = analyze(img, CFG)
            view = fork.steering(fork.measure(a), 'left')
            self.assertAlmostEqual(Follower(CFG).target(view, 'left', 77), 148.5, delta=2)

    def test_gap_and_tie_do_not_establish_a_surviving_arm(self):
        for x in (176, 300):
            j = JunctionTracker(CFG)
            for gap in (40, 44, 50, 54, 60, 64):
                j.update(pair(gap, 5), tracked_x=144)
            line = plain()
            line.rows = [(y, [x]) for y, _ in line.rows]
            events = [e for _ in range(3) for e in j.update(line)]
            self.assertFalse(any(e['side'] for e in events))
