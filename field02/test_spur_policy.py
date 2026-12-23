"""정방향 N06–N03 본선과 선반 T자에 같은 관측을 적용하는 오프라인 검사.

    python -B -m unittest field02.test_spur_policy -v

합성 영상과 지도상의 관측 이벤트만 사용한다. 실제 도착과 작업 허가를 검증하지
않는다. Navigator는 동작 종류를 받지 않으므로 경로와 작업의 일치 확인은
경로를 지정하는 쪽의 책임이다.
"""
from pathlib import Path
import unittest

import cv2
import numpy as np

from agv import robotcfg
from agv.link.task_msgs import TaskRejected, decode_action
from agv.nav import NavMap, Navigator
from field02 import approach
from field02.patch_exit import PatchExit


MAP = Path(__file__).resolve().parents[1] / 'maps' / 'mat_ssafy_v3.json'
MAIN = ['N06', 'J06', 'J07', 'N03']
HALF_PATCH = 75.  # mm, 150 mm square in the local field profile


class TestSpurPolicy(unittest.TestCase):
    def setUp(self):
        self.graph = NavMap.load(str(MAP))
        self.nav = Navigator(self.graph, start='N06', start_dir='f',
                             stop_offset_mm=HALF_PATCH)

    def first_hold(self, path):
        # A single planned mainline route is initially released ONLY to N06.
        nav = self.nav
        nav.set_route(path, release='N06')
        nav.on_patch('yellow', 0.)
        hold = nav.pop_stop()
        self.assertEqual((hold['reason'], hold['node'], hold['pos']),
                         ('nav_hold', 'N06', HALF_PATCH))
        self.assertTrue(hold['hold'])
        self.assertTrue(nav.holds_for('N06'))
        self.assertEqual(self.graph.spur_parent('D06'), 'N06')
        nav.on_tee_early(HALF_PATCH, side='left')
        nav.on_tee(HALF_PATCH, side='left')
        self.assertIsNone(nav.pop_stop())
        self.assertIsNone(nav.spur)
        self.assertEqual(nav.where()['next_node'], 'J06')

    def reach_red(self, path):
        self.first_hold(path)
        nav = self.nav
        nav.extend(path[-1])
        nav.resumed()
        # These are map odometry coordinates, not physical travel distances.
        pos = self.graph.edges['E7']['len']
        side = nav.choose_split(pos)
        self.assertEqual(side, 'left')  # left of the fork is the through route
        self.assertIsNone(nav.known_dead())
        nav.on_split(side, pos)
        self.assertEqual(nav.where()['edge'], 'E8')
        self.assertEqual(nav.where()['next_node'], 'J07')
        pos += self.graph.edges['E8']['len']
        nav.on_merge(pos)
        self.assertEqual(nav.where()['edge'], 'E9')
        self.assertEqual(nav.where()['next_node'], 'N03')
        self.assertIsNone(nav.pop_stop())
        self.assertIsNone(nav.spur)
        pos += self.graph.edges['E9']['len']
        nav.on_patch('red', pos)
        self.assertEqual(nav.where()['last_node'], 'N03')
        self.assertEqual(nav.relocalized, 0)
        return pos + HALF_PATCH

    def test_mainline_stop_survives_both_shelf_tees(self):
        self.assertIsNone(decode_action({'type': 'none'}, MAIN, self.graph))
        position = self.reach_red(MAIN)
        self.nav.on_tee_early(position, side='left')
        self.nav.on_tee(position, side='left')
        stop = self.nav.pop_stop()
        self.assertEqual((stop['reason'], stop['node']), ('nav_arrived', 'N03'))
        self.assertAlmostEqual(stop['pos'], position)
        self.assertIsNone(self.nav.spur)
        self.assertIsNone(self.nav.pop_stop())

    def test_release_only_to_j06_holds_before_fork(self):
        self.first_hold(MAIN)
        self.nav.extend('J06')
        self.nav.resumed()
        self.assertIsNone(self.nav.choose_split(self.graph.edges['E7']['len']))
        stop = self.nav.pop_stop()
        self.assertEqual((stop['node'], stop['reason']), ('J06', 'nav_hold'))
        self.assertTrue(stop['hold'])
        self.assertIsNone(self.nav.spur)

    def test_pick_requires_matching_shelf_endpoint(self):
        # The decoder checks a shelf task's endpoint. It cannot require a task
        # on a motion-only route; the navigator only sees the supplied nodes.
        pick = {'type': 'pick', 'shelf': 'N03', 'slot': 1}
        with self.assertRaises(TaskRejected):
            decode_action(pick, MAIN, self.graph)
        with self.assertRaises(TaskRejected):
            decode_action(pick, ['N06', 'D06'], self.graph)
        path = MAIN + ['D03']
        task = decode_action(pick, path, self.graph)
        self.assertEqual((task.action, task.shelf), ('load', 'N03'))
        position = self.reach_red(path)
        self.assertEqual(self.nav.pop_stop()['type'], 'spur_deadline')
        self.nav.on_tee(position, side='left')
        request = self.nav.pop_stop()
        self.assertEqual((request['type'], request['node'], request['via']),
                         ('enter_spur', 'D03', 'tee'))

    def test_shelf_tee_closing_does_not_advance_to_j06(self):
        # The left shelf stripe passes down through the control row. The
        # longitudinal line stays in place. No true fork has yet been seen.
        cfg = robotcfg.resolve(robot='physical-2').cfg
        runner = approach.approach(cfg, retry=True)
        detector = PatchExit(cfg)
        heights = [None] * 5 + [209, 215, 221] + list(range(225, 271, 5)) + [None] * 3
        opened = False
        for i, height in enumerate(heights):
            frame = np.full((240, 320, 3), (222, 232, 240), dtype=np.uint8)
            frame[150:, 80:240] = (35, 195, 235)
            frame[10, 10] = (i, 0, 0)
            cv2.line(frame, (193, 0), (193, 239), (28, 28, 28), 16)
            if height is not None:
                cv2.line(frame, (30, height - 65), (193, height), (28, 28, 28), 16)
            state = detector.update(frame)
            if state == 'observe':
                continue
            self.assertEqual(state, 'tracking')
            pair = approach.guard(runner, frame, .05)
            self.assertTrue(all(0. < value <= .45 for value in pair))
            trunk = approach.through_line(runner.last_an)
            self.assertAlmostEqual(trunk, 193., delta=1.)
            self.assertLessEqual(abs(runner.follow.last_x - trunk), 12.)
            self.assertIsNone(runner.choice)
            self.assertIsNone(runner.ex.spur)
            opened |= runner.junc.state == 'two'
        self.assertTrue(opened)
        self.assertEqual(runner.junc.state, 'one')
        where = runner.ex.where()
        self.assertEqual((where['last_node'], where['edge'], where['next_node']),
                         ('N06', 'E7', 'J06'))
        self.assertNotIn('split', [event['type'] for event in runner.log.events])
        self.assertIn('left', [e['side'] for e in runner.log.events if e['type'] == 'tee'])
        self.assertIsNone(runner.split_as_tee)  # no stale suppression of the actual J06


if __name__ == '__main__':
    unittest.main()
