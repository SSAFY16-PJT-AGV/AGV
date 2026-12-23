"""Spur exit tape geometry on synthetic 320 by 240 camera frames."""
import unittest

import numpy as np

from agv.linecam import DEFAULT_CONFIG, analyze
from agv.spur_start import mainline_at_exit


class ExitLineTests(unittest.TestCase):
    def setUp(self):
        self.mat = np.full((240, 320, 3), 200, np.uint8)
        blank = analyze(self.mat, DEFAULT_CONFIG)
        self.i = blank.ctrl_idx
        self.y = [y for y, _ in blank.rows]

    def tape(self):
        image = self.mat.copy()
        image[self.y[self.i-7]-5:self.y[self.i+2]+6, 148:189] = 40
        return image

    def reflected(self, level):
        image = self.tape()
        y = self.y[self.i]
        image[y-4:y+5, 148:189] = level
        return image

    def test_direct_and_reflected_tape_in_both_directions(self):
        for reflected in (False, True):
            image = self.reflected(100) if reflected else self.tape()
            for view, mid in ((image, 168.), (image[:, ::-1], 151.)):
                an = analyze(view, DEFAULT_CONFIG)
                self.assertEqual(bool(an.raw[self.i]), not reflected)
                self.assertTrue(all(an.raw[j] for j in range(self.i-7, self.i+3)
                                    if j != self.i))
                for width in (None, 40.):
                    with self.subTest(reflected=reflected, mid=mid, width=width):
                        x = mainline_at_exit(an, width)
                        self.assertIsNotNone(x)
                        self.assertAlmostEqual(x, mid, delta=2.)
                if reflected:
                    self.assertFalse(an.raw[self.i])

    def test_estimated_tape_width_and_current_candidates_must_agree(self):
        an = analyze(self.tape(), DEFAULT_CONFIG)
        self.assertIsNone(mainline_at_exit(an, 15.))
        image = self.tape()
        y = self.y[self.i]
        image[y-4:y+5, 65:91] = 40
        two = analyze(image, DEFAULT_CONFIG)
        self.assertEqual(len(two.raw[self.i]), 2)
        self.assertIsNone(mainline_at_exit(two))

    def test_one_or_two_dark_rows_cannot_end_a_turn(self):
        for n in (1, 2):
            image = self.mat.copy()
            image[self.y[self.i]-5:self.y[self.i+n-1]+6, 140:181] = 40
            an = analyze(image, DEFAULT_CONFIG)
            self.assertEqual(sum(bool(row) for row in an.raw), n)
            self.assertIsNone(mainline_at_exit(an))

    def test_prediction_alone_cannot_bridge_a_bright_gap(self):
        an = analyze(self.reflected(200), DEFAULT_CONFIG)
        self.assertFalse(an.raw[self.i])
        self.assertIsNone(mainline_at_exit(an, 40.))

    def test_shadow_flare_between_fit_and_probe_is_not_a_reflection(self):
        for reflected in (False, True):
            image = self.reflected(100) if reflected else self.tape()
            y = self.y[self.i-1]
            image[y-4:y+5, 113:224] = 40
            an = analyze(image, DEFAULT_CONFIG)
            self.assertIsNone(mainline_at_exit(an, 40.))

    def test_reflection_requires_contrast_on_both_flanks(self):
        y = self.y[self.i]
        for flank in (slice(0, 148), slice(189, 320)):
            image = self.reflected(100)
            image[y-4:y+5, flank] = 100
            an = analyze(image, DEFAULT_CONFIG)
            self.assertFalse(an.raw[self.i])
            self.assertIsNone(mainline_at_exit(an, 40.))

    def test_non_linear_edges_and_inconsistent_width_are_not_tape(self):
        for defect in ('zigzag', 'width'):
            image = self.tape()
            for y in self.y[self.i-7:self.i-1:2]:
                image[y-4:y+5] = 200
                if defect == 'zigzag':
                    image[y-4:y+5, 121:162] = 40
                else:
                    image[y-4:y+5, 120:217] = 40
            self.assertIsNone(mainline_at_exit(analyze(image, DEFAULT_CONFIG), 40.))
