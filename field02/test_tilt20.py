import ast
from pathlib import Path
import unittest
from unittest.mock import Mock,patch
from field02 import tilt20


class Tilt20(unittest.TestCase):
    def setUp(self):
        self.sdk=Mock(recovery_required=False)
        self.rows={i:dict(fault=0,drive=0,voltage=64,moving=0,torque=0,
                          goal=n,position=n,speed=0)
                   for i,n in enumerate((496,481,482,651,627),1)}
        self.writes=[]
        self.hold=Mock()
        def write(i,addr,value,*unused):
            self.writes.append((i,addr,value))
            self.rows[i][{40:'torque',42:'goal',46:'speed'}[addr]]=value
            if addr==42:
                self.rows[i]['position']=value
            return 0,0
        self.sdk.write_word.side_effect=write
        self.sdk.packet.write1ByteTxRx.side_effect=lambda port,*args:write(*args)

    def run_step(self,confirmed=True,exclusive=True,axis=5,drive_pan=False):
        original={i:dict(row) for i,row in self.rows.items()}
        with patch.object(tilt20.time,'sleep'),patch('builtins.print'):
            tilt20.adjust(self.sdk,lambda:exclusive,lambda *_:self.rows,self.hold,original,confirmed,axis,drive_pan)

    def test_drive_pan_neutral_only(self):
        with self.assertRaises(RuntimeError):
            self.run_step(axis=1,drive_pan=True)
        self.assertEqual(self.writes,[])
        self.rows[1].update(position=512,goal=512)
        self.run_step(axis=1,drive_pan=True)
        self.assertEqual(self.writes,[(1,46,50),(1,40,1),(1,42,505),(1,42,498),(1,42,491)])

    def test_base_only(self):
        self.run_step(axis=1)
        self.assertEqual(self.writes,[(1,46,50),(1,40,1),(1,42,504),(1,42,512)])

    def test_base_other_side_unpowered(self):
        self.rows[1]['position']=532
        self.run_step(axis=1)
        self.assertEqual(self.writes,[(1,42,532),(1,46,50),(1,40,1),(1,42,522),(1,42,512)])

    def test_base_wrong_positions(self):
        for position,torque in ((560,0),(512,0),(505,1)):
            self.rows[1].update(position=position,torque=torque)
            with self.assertRaises(RuntimeError):
                self.run_step(axis=1)
        self.assertEqual(self.writes,[])

    def test_remote_syntax(self):
        src=Path(tilt20.__file__).read_text(encoding='utf8').split('def launch():')[0]
        ast.parse(src,feature_version=(3,6))

    def test_camera_only(self):
        self.run_step()
        self.assertEqual(self.writes,[(5,46,50),(5,40,1),(5,42,620),(5,42,613),(5,42,606)])
        self.hold.assert_not_called()

    def test_powered(self):
        self.rows[5]['torque']=1
        self.run_step()
        self.assertNotIn((5,40,1),self.writes)

    def test_rejected_before_writes(self):
        for i,key,value in ((5,'goal',612),(5,'moving',1),(2,'fault',1),(3,'moving',1),
                            (5,'voltage',54),(5,'drive',301)):
            with patch.dict(self.rows[i],{key:value}), self.assertRaises(RuntimeError):
                self.run_step()
        for args in ((False,True),(True,False)):
            with self.assertRaises(RuntimeError):
                self.run_step(*args)
        self.assertEqual(self.writes,[])

    def test_unexpected_motion(self):
        original=self.sdk.write_word.side_effect
        def write(i,addr,value,*other):
            original(i,addr,value,*other)
            if addr==42:
                self.rows[2]['position']+=4
        self.sdk.write_word.side_effect=write
        with self.assertRaises(RuntimeError):
            self.run_step()
        self.hold.assert_called_once()
        self.assertEqual(self.writes[-1],(5,42,620))
