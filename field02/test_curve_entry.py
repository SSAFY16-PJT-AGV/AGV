"""Stationary mainline check using image fixtures only."""
import unittest
import cv2
import numpy as np
from agv import robotcfg
from field02.station_vehicle import mainline_aligned, StationCurveFollower, mapped_failure, check_drive_view
from types import SimpleNamespace
from field02.team_steering import TeamFollower
from unittest.mock import patch


class CurveStart(unittest.TestCase):
    def test_team_tilt_and_measured_view(self):
        measured={'1':-4.4,'5':24.8}
        for angle in (24.4,24.8,25.):
            check_drive_view({'1':-3.4,'5':angle},measured)
        for pan,tilt in ((-3.4,23.),(-3.4,27.),(-3.4,37.9),(0.,25.)):
            with self.assertRaises(RuntimeError):
                check_drive_view({'1':pan,'5':tilt},measured)

    def test_stop_reason_reports_last_detector_fault(self):
        rec=SimpleNamespace(_exit_fault=True,finished=False,log=SimpleNamespace(events=[]))
        self.assertEqual(mapped_failure(rec),'patch_exit_blocked')
        rec.log.events.extend([dict(msg='patch_exit_blocked',reason='old'),
                               dict(msg='patch_exit_blocked',reason='conflicting route or recovery'),
                               dict(msg='hold',reason='nav_off_route')])
        self.assertEqual(mapped_failure(rec),'patch_exit_blocked: conflicting route or recovery')
        rec._exit_fault=False
        self.assertEqual(mapped_failure(rec),'frame processing timeout')
        rec.finished=True
        rec.finish_reason='line_lost'
        self.assertEqual(mapped_failure(rec),'line_lost')

    def setUp(self):
        self.cfg=robotcfg.resolve(robot='physical-2').cfg
        self.gray=np.full((240,320),180,np.uint8)
        for y in range(144,240):
            x=round(np.interp(y,[144,169,174,181,193,206,218,230],
                               [228,204,201,197,191,186,182,180]))
            self.gray[y,x-14:x+15]=35

    def check(self,gray):
        return mainline_aligned(cv2.cvtColor(gray,cv2.COLOR_GRAY2BGR),gray,180.,self.cfg)

    def test_both_bends_and_centered_straight(self):
        self.assertTrue(self.check(self.gray))
        self.assertTrue(self.check(self.gray[:,::-1].copy()))
        self.gray[:]=180
        self.gray[:,146:175]=35
        self.assertTrue(self.check(self.gray))

    def test_gap_branch_and_out_of_range(self):
        self.assertFalse(self.check(np.roll(self.gray,20,axis=1)))
        for y in (181,193,212):
            gap=self.gray.copy()
            gap[y-3:y+4]=180
            self.assertFalse(self.check(gap))
        self.gray[177:199,112:129]=35
        self.assertFalse(self.check(self.gray))

    def test_curve_bounds_preserve_mean_and_direction(self):
        out=StationCurveFollower(self.cfg)
        for pair in ((.38,.1),(.388,.09),(.439,.03),(.085,.4),(.339,.203),(.22,.22)):
            with patch.object(TeamFollower,'command',return_value=pair):
                l,r=out.command(224,320,.05)
                self.assertAlmostEqual(l+r,sum(pair))
                self.assertTrue(.1<=min(l,r)<=max(l,r)<=.45 and abs(l-r)<=.28)
                self.assertGreaterEqual((l-r)*(pair[0]-pair[1]),0.)

    def test_brake_reverse_invalid_and_excess_remain_for_supervisor(self):
        out=StationCurveFollower(self.cfg)
        for pair in ((0.,0.),(-.22,.22),(.3,0.),(.46,.07),(.01,.03)):
            with patch.object(TeamFollower,'command',return_value=pair):
                self.assertEqual(out.command(224,320,.05),pair)
        self.assertEqual(out.command(None,320,.05),(0.,0.))
