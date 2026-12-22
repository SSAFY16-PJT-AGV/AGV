"""N02 slot 4. All control tests use a fake clock, bus and camera."""
from copy import deepcopy
import unittest
from agv.tools import shelf_lift as lift


class Scene:
    def __init__(self):
        self.now = 0.
        self.writes = []
        self.samples = []
        self.permit = True
        self.fresh = True
        self.rows = {}
        for i, (p, g, speed) in enumerate(((729,729,0), (356,355,20), (499,498,20),
                                           (464,464,20), (759,757,75)), 1):
            self.rows[i] = dict(position=p, goal=g, speed=speed, torque=int(i != 1),
                                drive=0, voltage=64, fault=0, moving=0)

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def live(self):
        return self.permit

    def frame(self):
        return self.fresh

    def read(self):
        self.now += .02
        if self.writes and self.samples:
            p, moving, drive = self.samples.pop(0)
            self.rows[2].update(position=p, moving=moving, drive=drive)
        return deepcopy(self.rows)

    def pair(self, goal):
        self.writes.append(goal)
        for i, value in zip((2,3), goal):
            self.rows[i]['goal'] = value
        self.rows[3]['position'] = goal[1]
        if goal[0] != lift.TARGET:
            self.samples = []
            self.rows[2].update(moving=0, drive=0)


class LiftTests(unittest.TestCase):
    def test_live_replay_ends_without_follow_or_retry(self):
        class Recorded(Scene):
            def pair(self, goal):
                super().pair(goal)
                if len(self.writes) == 1:
                    self.start = self.now

            def read(self):
                rows = super().read()
                if len(self.writes) == 1:
                    t = .329 if self.samples else .637
                    self.now = self.start+t
                elif len(self.writes) == 2:
                    rows[2]['position'] = 356
                return rows
        s = Recorded()
        s.samples = [(355,1,105),(355,0,180)]
        # Replay elapsed time after the write, including outer ownership scans.
        import unittest.mock as mock
        original = lift.checked_read
        def recorded_read(io):
            if len(io.writes)==1:
                return io.read()
            return original(io)
        with mock.patch.object(lift,'checked_read',recorded_read):
            result = lift.trial(s, True)
        self.assertEqual(result['status'],'no_progress')
        self.assertEqual(result['final'], (356,499))
        self.assertEqual(result['peak_drive'],180)
        self.assertEqual(s.writes, [(366,499), (355,499)])
        self.assertFalse(result['follow_started'])

    def test_hold_requires_three_confirmations_after_transient(self):
        class Transient(Scene):
            def read(self):
                rows = super().read()
                if len(self.writes)==2:
                    self.count += 1
                    rows[2]['moving'] = int(self.count==1)
                return rows
        s = Transient()
        s.count = 0
        r = lift.trial(s, True)
        self.assertTrue(r['hold_readback'])
        self.assertEqual(s.count,4)
        self.assertEqual(len(r['hold_trace']),4)
        self.assertEqual(len(s.writes),2)

    def test_field_checks_ownership_without_duplicate_scans(self):
        from agv.tools import teach_shelf
        class Fake:
            recovery_required=False
            def read_axis(self, i, *args):
                return Scene().rows[i]
        scans = []
        io = object.__new__(lift.Field)
        io.teach = teach_shelf
        io.bus = (Fake(),lambda:scans.append(1) or True)
        io.stopping = True
        self.assertEqual(lift.position(lift.checked_read(io)), (356,499))
        self.assertEqual(len(scans),2)
        io.bus = (Fake(),lambda:False)
        with self.assertRaises(RuntimeError):
            lift.checked_read(io)

    def test_initial_q3_goal_may_already_equal_position(self):
        s = Scene()
        s.rows[3]['goal'] = 499
        self.assertEqual(lift.trial(s)['status'], 'ready')
        self.assertFalse(s.writes)

    def test_sync_packet_is_big_endian_and_only_2_and_3(self):
        packets = []
        class Group:
            def __init__(self, port, packet, address, count):
                packets.append([address,count])
            def addParam(self, i, data):
                packets[-1].append((i, data))
                return True
            def txPacket(self):
                return 0
            def clearParam(self):
                pass
        lift.send_pair(Group, None, None, (366,497))
        self.assertEqual(packets, [[42,2,(2,[1,110]),(3,[1,241])]])
        for goal in ((300,499), (367,700), (360,), (370,499)):
            with self.assertRaises(lift.Abort):
                lift.send_pair(Group, None, None, goal)
        self.assertEqual(len(packets),1)

    def test_shelf_translation_on_synthetic_frames(self):
        import cv2
        import numpy as np
        a = np.random.RandomState(18).randint(0, 255, (720,1280,3), dtype=np.uint8)
        b = cv2.warpAffine(a, np.float32([[1,0,-3],[0,1,2]]), (1280,720))
        dx, dy = lift.background_shift(a,b)
        self.assertAlmostEqual(dx,-3,delta=.5)
        self.assertAlmostEqual(dy,2,delta=.5)
        self.assertIsNone(lift.background_shift(a*0,b*0))

    def test_ambiguous_partial_transmission(self):
        s=Scene()
        def partial(goal):
            s.writes.append(goal)
            s.rows[2]['goal']=goal[0]
        s.pair=partial
        r=lift.trial(s, True)
        self.assertFalse(r['hold_readback'])
        self.assertEqual(r['status'],'changed_goal')
        self.assertEqual(len(s.writes),1)

    def test_geometry_bounded_and_monotonic(self):
        last = 0
        for q2 in range(356, 367):
            q3 = lift.follow(q2)
            for dx, dz in lift.displacements(q2, q3):
                self.assertLess(abs(dx), .45)
                self.assertGreaterEqual(dz, 0)
            z = lift.displacements(q2, q3)[0][1]
            if q2 > 356:
                self.assertGreater(z, last)
            last = z
        self.assertEqual(lift.follow(356), 499)
        self.assertLess(lift.follow(366), 499)
        with self.assertRaises(ValueError):
            lift.follow(355)

    def test_no_writes_by_default(self):
        s = Scene()
        self.assertEqual(lift.trial(s)['status'], 'ready')
        self.assertEqual(s.writes, [])

    def test_wrong_start_or_unsafe(self):
        for k, name, v in ((2,'goal',363), (2,'position',354), (3,'torque',0),
                           (1,'moving',1), (5,'voltage',55), (3,'fault',1),
                           (4,'drive',140), (4,'goal',458), (3,'speed',0)):
            s = Scene()
            s.rows[k][name] = v
            with self.assertRaises(lift.Abort):
                lift.trial(s, True)
            self.assertFalse(s.writes)
        for field in ('permit','fresh'):
            s = Scene()
            setattr(s, field, False)
            with self.assertRaises(lift.Abort):
                lift.trial(s, True)
            self.assertFalse(s.writes)

    def test_old_stop_signal_then_progress(self):
        s = Scene()
        s.samples = [(355,1,120), (355,0,135), (358,1,150), (361,1,120),
                     (364,1,90), (366,0,0)]
        result = lift.trial(s, True)
        self.assertEqual(result['status'], 'reached')
        self.assertEqual(s.writes[0], (366,499))
        self.assertEqual(s.writes[-1], (366,lift.follow(366)))
        self.assertFalse(result['grasp_verified'])
        self.assertEqual(s.rows[4]['goal'],464)

    def test_same_resistance_does_not_prompt_stronger_retry(self):
        s = Scene()
        s.samples = [(355,1,120), (355,0,135)]
        r = lift.trial(s, True)
        self.assertEqual(r['status'], 'resistance')
        self.assertEqual(s.writes, [(366,499), (355,499)])
        self.assertTrue(r['hold_readback'])

    def test_clear_stall_and_partial(self):
        for pos, reason in [(356,'no_progress'), (360,'partial')]:
            s = Scene()
            s.samples = [(pos,0,45)]
            r = lift.trial(s, True)
            self.assertEqual(r['status'], reason)
            self.assertEqual(s.writes[-1][0], pos)

    def test_hard_limit_immediate(self):
        s = Scene()
        s.samples = [(357,1,185)]
        r = lift.trial(s, True)
        self.assertEqual(r['status'], 'drive_limit')
        self.assertEqual(s.writes, [(366,499), (357,499)])

    def test_lost_ownership_no_extra_packet(self):
        s = Scene()
        s.live = lambda: not s.writes
        r = lift.trial(s, True)
        self.assertFalse(r['hold_readback'])
        self.assertEqual(len(s.writes), 1)

    def test_camera_drift_or_short_lived_rise_is_not_success(self):
        before = (577,251,248)
        rise = (578,235,249)
        still = [(0,0),(0,1)]
        self.assertTrue(lift.visual_rise(before, [rise,rise], still))
        self.assertFalse(lift.visual_rise(before, [rise,before], still))
        self.assertFalse(lift.visual_rise(before, [rise,rise], [(0,-16)]*2))
        self.assertFalse(lift.visual_rise(before, [None,None], still))
