"""Offline physical-2 order and steering tests. All camera rows are synthetic."""
import unittest
from unittest.mock import patch

import numpy as np

from agv import robotcfg
from agv.linecam import analyze
from agv.link import FakeLink
from agv.nav import NavMap
from field02.station_vehicle import check_mapped, mapped_controller
from field02.team_steering import TeamNavigator, TeamRunner
from server.charge_trip import RAW, plan_trip


class TeamSteeringTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('socket.socket', side_effect=AssertionError('offline only')))
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('offline only')))
        self.cfg = robotcfg.resolve(robot='physical-2').cfg
        self.graph = NavMap(RAW)
        session = '0123456789abcdef'
        link = FakeLink('physical-2')
        link.hold_ready = True
        link.disconnect_pending = lambda: False
        link.publish_observation = lambda data: True
        plan = plan_trip(session, 'N08', 'E5', ['N03'])[1]
        self.assertEqual(plan['nodes'], ['N08', 'N06', 'J06', 'J07', 'N03'])
        self.ctl = mapped_controller(self.graph, self.cfg, link, session,
                                     ['N08', 'E5', plan['nodes']])
        self.assertFalse(check_mapped(self.ctl))
        link.send(plan)
        self.ctl.step(1.)
        self.assertTrue(check_mapped(self.ctl))
        self.nav, self.runner = self.ctl.nav, self.ctl.runner
        self.assertIsInstance(self.nav, TeamNavigator)
        self.assertIsInstance(self.runner, TeamRunner)
        self.assertIsNone(self.nav.through_patch('yellow'))
        self.runner.odo = self.graph.edges['E6']['len']
        self.nav.on_patch('yellow', self.runner.odo)
        self.runner.patch.seed('yellow')
        self.assertEqual(self.nav.through_patch('yellow'), ('N06', 'E7', 'left'))

    def image(self, *lines):
        frame = np.full((240, 320, 3), 220, np.uint8)
        for x in lines:
            frame[:, x-7:x+8] = 15
        return analyze(frame, self.cfg)

    def test_n06_shelf_nearer_image_center_is_excluded_until_clear(self):
        runner = self.runner
        tee = self.image(160, 182)
        left, right = runner._drive(tee, .03)
        self.assertGreater(left, right)
        self.assertGreater(right, 0.)
        self.assertTrue(runner.follow.track.excluded)
        self.assertEqual(runner.follow.last_x, 182.)
        self.assertEqual(tee.rows[tee.ctrl_idx][1], [160., 182.])
        runner.patch.seed(None)
        runner._drive(tee, .03)
        self.assertEqual(runner._through_visit, ('N06', 'E7', 'left'))
        self.assertEqual(runner.follow.last_x, 182.)
        runner._drive(self.image(182), .03)
        self.assertIsNone(runner._through_visit)

    def test_loss_does_not_coast_pivot_or_count_travel(self):
        runner = self.runner
        runner.last_cmd = runner._drive(self.image(160, 182), .03)
        self.assertTrue(all(runner.last_cmd))
        before = runner.odo
        runner.patch.seed(None)
        self.assertEqual(runner._drive(self.image(), .03), (0., 0.))
        self.assertEqual(runner.odo, before)
        self.assertIsNone(runner.search_side)
        self.assertTrue(runner.follow.reacquiring)

    def test_planned_junction_choice_overrides_shelf_filter(self):
        runner = self.runner
        runner._drive(self.image(160, 182), .03)
        runner.choice = 'left'
        runner._drive(self.image(160, 182), .03)
        self.assertIsNone(runner._through_visit)
        self.assertIsNone(runner.follow.track.side)
        self.assertEqual(runner.follow.last_x, 160.)

    def test_red_destination_preserves_visual_exit_and_fault_guard(self):
        runner, nav = self.runner, self.nav
        runner._drive(self.image(160, 182), .03)
        runner.patch.seed(None)
        runner.odo += self.graph.edges['E7']['len']
        self.assertEqual(nav.choose_split(runner.odo), 'left')
        nav.on_split('left', runner.odo)
        runner.odo += self.graph.edges['E8']['len']
        nav.on_merge(runner.odo)
        runner.odo += self.graph.edges['E9']['len']
        nav.on_patch('red', runner.odo)
        runner.patch.seed('red')
        self.assertEqual(nav.where()['last_node'], 'N03')
        self.assertIsNone(nav.through_patch('red'))
        runner._poll_policy()
        self.assertIsNotNone(runner._patch_exit)
        self.assertEqual(runner._stop_req['node'], 'N03')
        self.assertAlmostEqual(runner._stop_req['pos'] - runner.odo, 75.)
        self.assertEqual(runner._drive(self.image(), .03), (0., 0.))
        self.assertIsNone(runner._through_visit)
        self.assertTrue(runner._exit_fault)
        self.assertEqual(runner.hold_reason, 'nav_off_route')
        self.assertFalse(self.ctl.book.finished)
        self.assertFalse(self.ctl.link.tasks)
        with self.assertRaises(RuntimeError):
            check_mapped(self.ctl)


if __name__ == '__main__':
    unittest.main()
