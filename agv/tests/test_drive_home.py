"""Replay the D07 camera actuator separately from the wheel controller."""
import unittest
from unittest.mock import patch
import numpy as np
from agv import arm
from agv.task.drive_home import restore_drive_view


class Camera:
    recovery_required=False
    def __init__(self):
        self.rows={i:dict(position=p,goal=p,speed=75,torque=1,drive=0,voltage=65,
                          moving=0,fault=0) for i,p in enumerate([538,749,172,466,728],1)}
        self.writes=[]
        self.stall=False
        self.rebound=1

    def read_axis(self,i,clock,deadline):
        return dict(self.rows[i])

    def write_word(self,i,address,v,clock,deadline):
        p=self.rows[5]['position']
        if i!=5 or address!=42 or not 523<=v<=p or p-v>13:
            raise AssertionError((i,address,v,p))
        self.writes.append((i,address,v))
        if v==p:
            # The earlier loop rewrote each measured point, then rebounded.
            self.rows[5].update(goal=v,position=p+self.rebound,drive=0)
        else:
            error=4+len(self.writes)%2
            self.rows[5].update(goal=v,position=p if self.stall else v+error,drive=75)


class HomeTests(unittest.TestCase):
    def setUp(self):
        self.sdk=Camera()
        self.active=True
        self.own=True
        self.report={'tilt':[]}
        self.saved={'1':5.5,'2':50.,'3':-72.2,'5':2.3}
        self.texture=np.random.RandomState(1).randint(0,255,(360,640,3),np.uint8)

    def camera(self):
        return np.roll(self.texture,(self.sdk.rows[5]['position']-728)*2,axis=0)

    def home(self,**opts):
        with patch('time.sleep'):
            return restore_drive_view((self.sdk,None,lambda:self.own),lambda:self.active,
                      self.camera,self.saved,self.sdk.rows[5]['goal'],[538,749,172,466],
                      self.report,lambda p:None,**opts)

    def test_camera_only_unloads_partial_progress_before_continuing(self):
        class Partial(Camera):
            def write_word(self,i,address,v,clock,deadline):
                super().write_word(i,address,v,clock,deadline)
                if len(self.writes)==1:
                    self.rows[5].update(position=v+6,drive=105)
                elif len(self.writes)==2 and jam:
                    self.rows[5].update(drive=45)
        for jam in (True,False):
            self.sdk=Partial()
            self.sdk.rows[5].update(goal=683,position=683)
            self.report={'tilt':[]}
            with self.assertRaises(RuntimeError):
                self.home()
            self.assertFalse(self.sdk.writes)
            if jam:
                with self.assertRaises(RuntimeError):
                    self.home(camera_only=True)
                self.assertEqual(len(self.sdk.writes),2)
            else:
                self.home(camera_only=True)
                self.assertTrue(523<=self.sdk.rows[5]['position']<=529)
            self.assertEqual(self.sdk.writes[:2],[(5,42,671),(5,42,677)])

    def test_team_saved_pose_scoped_to_tilt_and_no_intermediate_rewrites(self):
        with patch.object(arm,'apply_saved',side_effect=AssertionError('full arm disabled')), \
                patch.object(arm,'saved_pose',wraps=arm.saved_pose) as apply:
            self.home()
            self.assertEqual(apply.call_count,1)
            self.assertEqual(self.report['drive_pose']['saved'],2.3)
        self.assertTrue(523<=self.sdk.rows[5]['position']<=529)
        self.assertEqual(len(self.report['tilt'])+1,len(self.sdk.writes))
        self.assertTrue(all(d['dy']<0 for d in self.report['tilt']))
        self.assertIsNone(arm._backend)

    def test_failed_start_never_writes(self):
        for k,v in [('speed',150),('voltage',55),('fault',1),('moving',1),('torque',0),('drive',310)]:
            self.sdk=Camera()
            self.sdk.rows[5][k]=v
            with self.assertRaises(RuntimeError): self.home()
            self.assertFalse(self.sdk.writes)
        self.sdk=Camera()
        self.saved['5']=5.
        with self.assertRaises(RuntimeError): self.home()
        self.assertFalse(self.sdk.writes)

    def test_rebound_beyond_calibrated_view_blocks_departure(self):
        self.sdk.rebound=2
        with self.assertRaises(RuntimeError): self.home()
        self.assertEqual(self.sdk.rows[5]['position'],530)
        self.assertIsNone(arm._backend)

    def test_stale_or_lost_feedback_never_starts_the_next_increment(self):
        for failure in ('image','link','jam','fixed','owner'):
            self.sdk=Camera()
            self.active=self.own=True
            self.sdk.stall=failure=='jam'
            original=self.camera
            def source():
                if self.sdk.writes:
                    if failure=='link': self.active=False
                    if failure=='fixed': self.sdk.rows[1]['goal']+=10
                    if failure=='owner': self.own=False
                return self.texture if failure=='image' else original()
            with patch.object(self,'camera',source):
                with self.assertRaises(RuntimeError): self.home()
            self.assertLessEqual(len(self.sdk.writes),2)
            self.assertIsNone(arm._backend)


if __name__=='__main__':
    unittest.main()
