"""Stationary departure evidence from the last two scan heights only."""
import copy
import unittest
from unittest.mock import patch

import numpy as np

from agv.tests import test_spur_alignment as alignment


class FootprintTests(unittest.TestCase):
    def setUp(self):
        self.case = alignment.AlignmentTests()
        self.case.setUpClass()
        self.case.setUp()

    def view(self, defect=None):
        an = self.case.view(defect=defect, direct=True)
        an.raw_all = copy.deepcopy(an.raw)
        an.raw[-1] = []
        an.raw_all[-1] = []
        y = an.rows[-1][0]
        an.rows[-1] = (y, [])
        an.widths[-1] = []
        an.line_mask[y] = 0
        an.hsv = np.empty_like(self.case.image)
        an.hsv[:] = (0, 170, 165)
        an.hsv[30:60] = (0, 25, 80)
        an.hsv[60:, 140:181] = (0, 25, 100)
        return an

    def test_continuous_footprint_confirms_without_changing_input(self):
        an = self.view()
        before = copy.deepcopy(an)
        self.case.confirm(an)
        for key in ('raw', 'raw_all', 'rows', 'widths'):
            self.assertEqual(getattr(an, key), getattr(before, key))
        np.testing.assert_array_equal(an.hsv, before.hsv)
        np.testing.assert_array_equal(an.line_mask, before.line_mask)

    def test_approach_does_not_reuse_start_recovery(self):
        self.case.confirm(self.view())
        with patch.object(self.case.d, '_start_rows', side_effect=AssertionError('moving')):
            self.case.step(self.view())

    def test_every_image_row_must_show_a_single_contrasting_stripe(self):
        for y in (120, 125, 130):
            for defect in ('break', 'split', 'wide', 'narrow', 'pale', 'bright', 'saturated'):
                with self.subTest(y=y, defect=defect):
                    self.case.begin('D03')
                    an = self.view()
                    row = an.hsv[y]
                    if defect == 'break':
                        row[:] = (0, 170, 165)
                    elif defect == 'split':
                        row[155:166] = (0, 170, 165)
                    elif defect == 'wide':
                        row[125:196] = (0, 25, 100)
                    elif defect == 'narrow':
                        row[140:153] = row[168:181] = (0, 170, 165)
                    elif defect == 'pale':
                        row[:140, 1] = 80
                    elif defect == 'bright':
                        row[140:181, 2] = 150
                    else:
                        row[140:181, 1] = 105
                    self.case.idle(an)
                    self.assertEqual(self.case.d.count, 0)

    def test_missing_second_scan_or_ambiguous_start_resets_confirmation(self):
        for defect in ('control', 'split', 'bar', 'wrong_color', 'two_missing', 'no_hsv',
                       'raw_only', 'dropped_side', 'second_stripe'):
            with self.subTest(defect=defect):
                self.case.begin('D03')
                self.case.idle(self.view())
                self.assertEqual(self.case.d.count, 1)
                an = self.view(defect)
                if defect == 'wrong_color':
                    an.patch_fracs = {'blue': .6}
                elif defect == 'two_missing':
                    an.raw[-2] = an.raw_all[-2] = []
                elif defect == 'no_hsv':
                    del an.hsv
                elif defect == 'raw_only':
                    an.raw_all[-1] = [(30, 60)]
                elif defect == 'dropped_side':
                    an.dropped_sides = {'right'}
                elif defect == 'second_stripe':
                    an.hsv[125, 225:266] = (0, 25, 100)
                self.case.idle(an)
                self.assertEqual(self.case.d.count, 0)
