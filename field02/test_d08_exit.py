"""In-memory D08 camera and route fixtures. No hardware or live orders."""
import unittest

import numpy as np

from agv import robotcfg
from agv.linecam import analyze
from agv.link import MapGeometry
from agv.nav import NavMap
from agv.spur_start import SpurNavigator
from field02.d08_exit import D08Departure
from field02.station_vehicle import StationLog
from field02.team_steering import TeamRunner
from server.charge_trip import RAW, plan_trip


class TestD08Exit(unittest.TestCase):
    def setUp(self):
        graph = NavMap(RAW)
        self.nav = SpurNavigator(graph, 'D08', hold_at_end=True, stop_offset_mm=75.)
        self.d = self.nav.departure = D08Departure(graph, 'D08')
        self.nav.set_route(plan_trip('0123456789abcdef', 'D08', 'E_D08', ['N03'])[1]['nodes'], 'N03')
        self.cfg = robotcfg.resolve(robot='physical-2').cfg
        self.r = TeamRunner(self.cfg, StationLog(), mode='drive', explorer=self.nav,
                            robot_id='physical-2', speed_mm_s=36.42*.3/.271)
        self.tick = 0

    def frame(self, shift=0):
        self.tick += 1
        frame = np.full((240,320,3), 205, np.uint8)
        frame[0,0] = self.tick % 255
        frame[150+shift:,75:245] = (172, 120, 0)
        frame[205+shift:230+shift] = 55
        frame[230+shift:,145:175] = 55
        return frame

    def step(self, shift=0, dt=.05):
        return self.r.step(self.frame(shift), dt)

    def start(self):
        self.assertTrue(self.d.aligned(self.frame()))
        self.assertEqual(self.step(), (0.,0.))
        self.assertEqual(self.step(), (0.,0.))
        self.assertEqual(self.step(), (.3,.3))

    def cross(self):
        self.start()
        for shift in range(2, 91, 2):
            self.assertEqual(self.step(shift), (.3,.3))
        self.assertEqual(self.d.phase, 'offset')

    def test_guarded_crossing_and_left_pivot(self):
        self.cross()
        self.assertEqual(self.d.report(MapGeometry(RAW), 110.)[3], 0.)
        self.assertEqual(self.d.report(MapGeometry(RAW), 184.)[3], .5)
        for i in range(95):
            if self.step(100) == (0.,0.):
                break
        self.assertFalse(self.r.finished)
        self.assertEqual(self.d.phase, 'pivot')
        self.assertTrue(255 < self.r.odo <= 258)
        self.assertLess(self.d.elapsed, 7.)
        self.assertEqual((self.r._piv['kind'], self.r._piv['side']), ('spur_out','left'))
        self.assertEqual(self.r._step_pivot(analyze(self.frame(100), self.cfg), .05), (-.22,.22))

    def test_missing_t_bar_and_missing_patch_are_rejected(self):
        frame = self.frame()
        frame[205:230] = 180
        self.assertFalse(self.d.aligned(frame))
        self.assertFalse(self.d.aligned(self.frame(105)))
        self.assertFalse(self.d.aligned(np.zeros((240,320), np.uint8)))

    def test_clipped_transverse_line_requires_both_wings_and_reduces_offset(self):
        frame = self.frame()
        frame[:160] = 205
        frame[160:222, 75:245] = (172,120,0)
        frame[205:222, :75] = frame[205:222, 245:] = 205
        frame[222:] = 55
        self.assertTrue(self.d.aligned(frame))
        for n in range(3):
            frame[0,0] = n
            self.r.step(frame, .05)
        self.assertEqual(self.d.phase, 'approach')
        self.assertAlmostEqual(self.d.pivot_at, 258. - 17*20/26)
        self.assertLess(self.d.pivot_at, 258.)
        frame[222:,215:225] = 200
        self.assertFalse(self.d.aligned(frame))
        self.assertFalse(self.d.aligned(self.frame(23)))

    def test_clipped_patch_quantization_requires_agreeing_rows(self):
        f = np.full((240,320,3),205,np.uint8)
        f[159:221,77:247]=(172,120,0)
        f[221:]=55
        self.d.center=168.63
        self.assertTrue(self.d.aligned(f))
        far=f.copy()
        far[159:221,73:243]=(172,120,0)
        far[159:221,243:247]=205
        self.assertFalse(self.d.aligned(far))
        shaky=f.copy()
        shaky[167:170,77:89]=205
        self.assertFalse(self.d.aligned(shaky))
        occluded=f.copy()
        occluded[163:167,110:210]=30
        self.assertFalse(self.d.aligned(occluded))

    def test_unexplained_loss_is_not_crossing(self):
        self.start()
        self.assertEqual(self.step(99), (0.,0.))
        self.assertTrue(self.r.finished)

    def test_visible_reversal_stops(self):
        self.start()
        self.step(9)
        self.assertEqual(self.step(1), (0.,0.))
        self.assertTrue(self.r.finished)

    def test_still_patch_stops_before_estimated_departure(self):
        self.start()
        for _ in range(20):
            if self.step() == (0.,0.):
                break
        self.assertTrue(self.r.finished)

    def test_reappearing_patch_stops(self):
        self.cross()
        self.assertEqual(self.step(82), (0.,0.))
        self.assertTrue(self.r.finished)

    def test_changed_speed_and_stale_dispatch_cannot_start(self):
        self.r.speed_mm_s = 100.
        self.assertEqual(self.step(), (0.,0.))
        self.assertTrue(self.r.finished)
        self.setUp()
        self.assertEqual(self.step(dt=.15), (0.,0.))
        self.assertTrue(self.r.finished)


if __name__ == '__main__':
    unittest.main()
