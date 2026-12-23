"""Synthetic images and the unmodified team vision algorithm, no devices."""
import unittest

import numpy as np

from agv import robotcfg
from field02.patch_exit import PatchExit


YELLOW = (35, 195, 235)
RED = (40, 40, 200)


def frame(i, top=None, bottom=240, color=YELLOW, width=110):
    image = np.full((240, 320, 3), (222, 232, 240), dtype=np.uint8)
    if top is not None:
        image[top:bottom, 160-width//2:160+width//2] = color
    image[:, 151:170] = (28, 28, 28)
    image[20, 20] = (i % 255, 120, 110)  # independent synthetic frames
    return image


class TestPatchExit(unittest.TestCase):
    def setUp(self):
        self.detector = PatchExit(robotcfg.resolve(robot='physical-2').cfg)
        self.index = 0

    def step(self, *args, **kwargs):
        self.index += 1
        return self.detector.update(frame(self.index, *args, **kwargs))

    def acquire(self, top=200):
        self.assertEqual(['observe', 'observe', 'tracking'], [self.step(top) for _ in range(3)])
        self.assertFalse(self.detector.movement_detected)

    def edge(self):
        self.acquire()
        for top in (205, 212, 219, 225, 231, 236):
            self.assertEqual('tracking', self.step(top), self.detector.reason)
        self.assertTrue(self.detector.movement_detected)

    def test_initial_absence_latches_even_if_yellow_appears_later(self):
        self.assertEqual('blocked', self.step())
        self.assertEqual('blocked', self.step(180))

    def test_tiny_initial_sliver_cannot_establish_descent(self):
        self.assertEqual('blocked', self.step(237))

    def test_already_partial_then_clear_bottom_exit(self):
        self.edge()
        self.assertEqual(['hold'] * 4 + ['arrived'], [self.step() for _ in range(5)])
        self.assertEqual('arrived', self.step(160))

    def test_unclipped_patch_then_clipped_and_shrinking(self):
        for bottom in (215, 215, 215, 221, 228, 235):
            self.assertIn(self.step(bottom - 60, bottom), ('observe', 'tracking'))
        for top in (180, 192, 205, 216, 225, 234):
            self.assertEqual('tracking', self.step(top))
        self.assertEqual('hold', self.step())
        self.assertEqual('blocked', self.step(230))
        self.assertEqual('blocked', self.step())

    def test_sudden_occlusion_cannot_be_counted_as_exit(self):
        self.acquire()
        self.assertEqual('blocked', self.step())
        self.assertTrue(all(self.step() == 'blocked' for _ in range(6)))

    def test_shrink_without_downward_motion(self):
        self.acquire()
        for width in (100, 85, 65, 50):
            self.assertEqual('tracking', self.step(200, width=width))
        self.assertFalse(self.detector.movement_detected)
        self.assertEqual('blocked', self.step())

    def test_wrong_color_after_descent(self):
        self.edge()
        self.assertEqual('blocked', self.step(140, color=RED))

    def test_missing_line_after_descent(self):
        self.edge()
        self.assertEqual('blocked', self.detector.update(np.zeros((240, 320, 3), np.uint8)))

    def test_repeated_frame_cannot_confirm_exit(self):
        self.edge()
        missing = frame(99)
        self.assertEqual('hold', self.detector.update(missing))
        self.assertEqual('blocked', self.detector.update(missing.copy()))

    def test_invalid_input_fails_closed(self):
        for bad in (None, np.zeros((240, 320), np.uint8), np.zeros((240, 320, 3), float)):
            detector = PatchExit(self.detector.cfg)
            self.assertEqual('blocked', detector.update(bad))

    def test_abrupt_partial_mask_is_not_progress(self):
        self.acquire(145)
        self.assertEqual('blocked', self.step(231))

    def test_short_exit_on_team_mat_with_stationary_confirmation(self):
        from sim.mat.run_sim import CAM, Mat
        from sim.mat.v3_scenarios import MAT
        mat = Mat(MAT)
        cx, cy = next(p['center'] for p in mat.d['patches'] if p['node'] == 'N06')
        # Distances here belong only to the simulator's camera. The simulated
        # pose stays fixed during both the initial check and all five exit views.
        states = []
        for index, distance in enumerate([50] * 3 + list(range(45, 5, -5)) + [5] * 5):
            view = mat.camera_view((cx + distance, cy, np.pi), CAM)
            view[17, 12] = (index, 0, 0)
            states.append(self.detector.update(view))
        self.assertEqual(['observe', 'observe'] + ['tracking'] * 9, states[:-5])
        self.assertEqual(['hold'] * 4 + ['arrived'], states[-5:])


if __name__ == '__main__':
    unittest.main()
