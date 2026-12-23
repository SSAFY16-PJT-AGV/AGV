"""Offline N06 approach regressions. No Jetson, motor board or MQTT access."""
import unittest
from unittest.mock import patch

import numpy as np

from agv import robotcfg
from field02 import approach, east_drive
from field02.test_approach import FakeDrive
from sim.mat.run_sim import Mat
from sim.mat.v3_scenarios import MAT


class MatCamera:
    def __init__(self, mat, center, speed):
        self.mat=mat
        self.now=0.
        self.center=center
        self.x=1148 if center else 422
        self.speed=speed
        self.delay=None
        self.frozen=None

    def monotonic(self):
        return self.now

    def read(self):
        self.now+=.04 if self.delay is None or self.now<self.delay else .20
        if self.frozen is not None:
            return self.frozen
        self.x+=.04*self.speed
        view=self.mat.camera_view((self.x,148,0.),
            dict(near_mm=244,far_mm=3250,near_width_mm=220,far_width_mm=4900))
        if self.center:
            view=np.roll(view,-max(0,round(34-(self.x-1148)*.42)),axis=1)
        elif self.x<600:
            # Small further patch near the horizon in the initial E10 view.
            view[24:30,108:194]=(230,230,230)
            view[31:36,152:171]=(15,180,225)
        view[0,0,0]=round(self.now*25)%255
        return view


class EastDriveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg=robotcfg.resolve(robot='physical-2').cfg
        cls.mat=Mat(MAT)
        for p in cls.mat.d['patches']:
            p['size']=[150,150]
        cls.mat.image=cls.mat.render()

    def drive(self,camera):
        motors=FakeDrive()
        info={}
        with patch.object(approach,'time',camera),patch.object(east_drive,'time',camera), \
                patch.object(east_drive,'CENTER_RETURN',camera.center,create=True):
            try:
                result=east_drive.run_return(camera,self.cfg,motors,[],info)
            finally:
                self.assertEqual(motors.calls[-1],(0.,0.))
                self.assertTrue(all((left==right==0) or (0<left<=.4 and 0<right<=.4)
                                    for left,right in motors.calls))
                self.assertLessEqual(info['elapsed_s'],12.2 if camera.center else 25.2)
        return result,info

    def test_real_order_of_visual_events_without_shelf_turn(self):
        c=MatCamera(self.mat,False,100)
        result,info=self.drive(c)
        self.assertEqual(info['route_events'],['N03','J07','J06','N06'])
        self.assertTrue(info['return_motion'] and info['yellow_exit'])
        self.assertAlmostEqual(info['measured_base_mm_s'],100,delta=4)
        self.assertIn('estimate',result[0])
        self.assertLess(abs(c.x-1493),75)

    def test_offset_yellow_approach(self):
        c=MatCamera(self.mat,True,50)
        result,info=self.drive(c)
        self.assertTrue(info['return_motion'] and info['yellow_exit'])
        self.assertAlmostEqual(info['measured_base_mm_s'],50,delta=3)
        self.assertLess(abs(c.x-1493),75)
        self.assertNotIn('reached_confirmed',info)

    def test_frame_timeout_or_freeze_stops(self):
        c=MatCamera(self.mat,True,50)
        c.delay=.13
        with self.assertRaisesRegex(RuntimeError,'late eastbound'):
            self.drive(c)
        c=MatCamera(self.mat,True,50)
        c.frozen=c.read()
        with self.assertRaisesRegex(RuntimeError,'late eastbound'):
            self.drive(c)
