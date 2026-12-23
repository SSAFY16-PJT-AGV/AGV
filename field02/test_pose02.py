import unittest
from unittest.mock import Mock, patch
from field02.pose02 import pan


class PoseTests(unittest.TestCase):
    def setUp(self):
        self.sdk = Mock()
        self.rows = {i: dict(fault=0, drive=0, voltage=64, moving=0, torque=0,
                             goal=n, position=n, speed=0)
                     for i,n in enumerate((509,474,484,651,627),1)}
        self.writes = []
        self.hold = Mock()
        def write(i, addr, value, *unused):
            self.writes.append((i,addr,value))
            self.rows[i][{40:'torque',42:'goal',46:'speed'}[addr]]=value
            if addr==42:
                self.rows[i]['position']=value
            return 0,0
        self.sdk.write_word.side_effect=write
        self.sdk.packet.write1ByteTxRx.side_effect=lambda port,*args:write(*args)

    def attempt(self,confirmed=True):
        with patch('field02.pose02.time.sleep'):
            pan(self.sdk, lambda:True, Mock(), lambda *args:self.rows, self.hold,confirmed)

    def test_pan_only(self):
        self.attempt()
        self.assertEqual(self.writes,[(1,46,60),(1,40,1),(1,42,491)])
        self.hold.assert_not_called()

    def test_wrong_pose_no_command(self):
        for key,bad in [('position',505),('goal',490),('torque',1),('moving',1),('voltage',54),('fault',1)]:
            with patch.dict(self.rows[1],{key:bad}),self.assertRaises(RuntimeError):
                self.attempt()
        with self.assertRaises(RuntimeError):
            self.attempt(False)
        self.assertEqual(self.writes,[])
