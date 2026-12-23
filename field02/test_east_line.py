"""Offline stripe geometry tests with the team's Mat and physical-2 profile."""
import math
import unittest

import numpy as np

from agv import robotcfg
from agv.linecam import analyze
from field02.east_line import east_line
from sim.mat.run_sim import Mat
from sim.mat.v3_scenarios import MAT


class TestEastLine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = robotcfg.resolve(robot='physical-2').cfg
        cls.cfg = dict(cfg, line=dict(cfg['line'], v_split=.42))
        cls.mat = Mat(MAT)
        for patch in cls.mat.d['patches']:
            patch['size'] = [cfg['patch']['length_mm']] * 2
        cls.mat.image = cls.mat.render()
        # Example projection, not measured intrinsics.
        cls.camera = dict(near_mm=244, far_mm=3250, near_width_mm=220, far_width_mm=4900)

    def east(self, x, lateral=0., degrees=0.):
        pose = (x, 148.+lateral, math.radians(degrees))
        return analyze(self.mat.camera_view(pose, self.camera), self.cfg)

    def test_j07_right_hand_through_line(self):
        for west in (133, 165):
            a = self.east(693-west)
            row = a.rows[a.ctrl_idx][1]
            self.assertEqual(len(row), 2)
            self.assertGreater(row[1]-row[0], 32.)
            self.assertAlmostEqual(east_line(a), row[1], delta=2.)

    def test_j06_merge_does_not_pull_left(self):
        a = self.east(920)
        self.assertLess(a.rows[a.ctrl_idx][1][0], 149.)
        self.assertAlmostEqual(east_line(a), 160., delta=2.)

    def test_right_shelf_tee_with_control_row_filtered(self):
        a = self.east(1220)
        self.assertGreater(a.patch_fracs['yellow'], .20)
        self.assertEqual([], a.rows[a.ctrl_idx][1])
        self.assertAlmostEqual(east_line(a, previous_x=160.), 160., delta=2.)
        # A fresh frame must still show the underlying continuous stripe.
        a.line_mask[192:195, :] = 0
        with self.assertRaises(RuntimeError):
            east_line(a, previous_x=160.)

    def test_straight_segment_and_bounds(self):
        positions = list(range(528, 1390, 13)) + [1390]
        prev = None
        for x in positions:
            result = east_line(self.east(x), prev)
            self.assertIsInstance(result, float)
            self.assertAlmostEqual(result, 159.5, delta=2.5, msg=str(x))
            prev = result
        for x in (1430, 1460, 1493):
            with self.subTest(x=x), self.assertRaises(RuntimeError):
                east_line(self.east(x), prev)

    def test_alignment_is_observed_and_not_forced_to_center(self):
        for x in (528, 560, 870, 930, 1220, 1340):
            for sign in (-1, 1):
                for lateral, degrees in ((sign*10, 0), (0, sign*2)):
                    with self.subTest(x=x, lateral=lateral, degrees=degrees):
                        target = east_line(self.east(x, lateral, degrees))
                        self.assertAlmostEqual(target, 159.5+sign*11.5, delta=3.)

    def test_prior_cannot_fill_a_gap_or_allow_a_jump(self):
        with self.assertRaises(RuntimeError):
            east_line(None, previous_x=160.)
        good = self.east(600)
        for previous in (float('nan'), float('inf'), 115.):
            with self.subTest(previous=previous), self.assertRaises(RuntimeError):
                east_line(good, previous)
        for pose in ((560, 0, 14), (528, 0, 8), (600, 42, 0)):
            with self.subTest(pose=pose), self.assertRaises(RuntimeError):
                east_line(self.east(*pose))

    def test_reject_missing_split_ambiguous_and_occluded_stripes(self):
        for stripes in ([], [(126, 145), (174, 193)], [(110, 208)], [(24, 40)]):
            frame = np.full((240, 320, 3), 220, dtype=np.uint8)
            for lo, hi in stripes:
                frame[:, lo:hi] = 24
            with self.subTest(stripes=stripes), self.assertRaises(RuntimeError):
                east_line(analyze(frame, self.cfg), 160.)
        frame = np.full((240, 320, 3), 220, dtype=np.uint8)
        frame[:, 150:170] = 24
        frame[197:202] = 220  # break strictly between team scan rows
        with self.assertRaises(RuntimeError):
            east_line(analyze(frame, self.cfg), 160.)


if __name__ == '__main__':
    unittest.main()
