"""Mapped forks, independent of patch colour and travel direction."""
from pathlib import Path
import unittest

from agv.linecam import DEFAULT_CONFIG as CFG, JunctionTracker, RouteFork
from agv.nav import NavMap, Navigator
from agv.nav.navigator import Hyp
from agv.tests.test_through_tracking import frame


def opening(step, mirror=False):
    # A real pair opens progressively on the far rows while the control
    # row is split into three fragments.
    lines = []
    for i in range(14):
        d = step + 6 - i
        if i == 10:
            runs = [(109, 116), (125, 137), (165, 198)]
        elif d >= 0:
            runs = [(110, 140), (148+5*d, 178+5*d)]
        else:
            runs = [(110, 178)]
        lines.append(runs)
    return frame(lines, mirror)


class RouteForkTest(unittest.TestCase):
    def test_expected_direction_needs_a_unique_released_visit(self):
        m = NavMap.load(str(Path(__file__).resolve().parents[2]/'maps/mat_ssafy_v3.json'))
        tested = set()
        for eid, edge in m.edges.items():
            start, node, direction = edge['from'], edge['to'], edge['dir']
            if m.kind_seen(node, direction) != 'split':
                continue
            for side, out in m.branches_seen(node, direction).items():
                nav = Navigator(m)
                nav.route = [start, node, m.edges[out]['to']]
                nav._target_i, nav.allowed = 2, {eid, out}
                nav.hyps = [Hyp(eid, 0, 0, start, None)]
                self.assertEqual(nav.expected_fork()[-1], side)
                tested.add((direction, side))
                nav._target_i = 1
                self.assertIsNone(nav.expected_fork())
                nav._target_i, nav.allowed = 2, {eid}
                self.assertIsNone(nav.expected_fork())
                nav.allowed.add(out)
                nav.spur = {'state': 'armed'}
                self.assertIsNone(nav.expected_fork())
                nav.spur = None
                nav.hyps.append(Hyp(out, 0, 0, node, None))
                self.assertIsNone(nav.expected_fork())
        self.assertEqual(len(tested), 4)

    def test_confirm_from_adjacent_rows_without_changing_measurement(self):
        for mirror, side in ((False,'left'), (True,'right')):
            j, fork = JunctionTracker(CFG), RouteFork(CFG)
            for t in range(8):
                a = opening(t, mirror)
                j.update(a)
                self.assertFalse(j.in_split)
                if fork.observe(a, j, ('visit', side), 175 if mirror else 144):
                    break
            self.assertTrue(j.in_split)
            self.assertTrue(j.just_changed)
            self.assertGreaterEqual(t, 4)
            view = fork.steering(a, side)
            self.assertEqual(len(view.rows[view.ctrl_idx][1]), 2)
            self.assertEqual(len(a.rows[a.ctrl_idx][1]), 3)
            self.assertEqual(a.ctrl_idx, 10)

    def test_no_evidence_carries_between_visits_or_across_patch(self):
        for mode in ('new visit', 'patch', 'unknown', 'only one row', 'stale', 'detached'):
            j, fork = JunctionTracker(CFG), RouteFork(CFG)
            for t in range(7):
                a = opening(t)
                visit = ('route', 'left')
                if mode == 'new visit':
                    visit = (t, 'left')
                elif mode == 'patch':
                    a.patch_fracs = {'any': .5}
                elif mode == 'unknown' or (mode == 'stale' and t%2):
                    visit = None
                elif mode == 'only one row':
                    for i in range(7, 10):
                        a.rows[i] = (a.rows[i][0], [144.])
                        a.widths[i] = [68]
                j.update(a)
                tracked = 300 if mode == 'detached' else 144
                self.assertFalse(fork.observe(a, j, visit, tracked), mode)
                self.assertFalse(j.in_split)
