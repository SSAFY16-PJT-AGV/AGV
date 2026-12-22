"""Same physical visit across a calibrated boundary, without suppressing new visits."""
from copy import deepcopy
import unittest

import cv2
import numpy as np

from agv.linecam import DEFAULT_CONFIG, PatchTracker, analyze


class PatchIdentity(unittest.TestCase):
    def setUp(self):
        self.cfg = deepcopy(DEFAULT_CONFIG)
        self.cfg['patch']['colors'] = {
            'a': [[91,100]], 'b': [[104,124]], 'c': [[40,90]],
            'd': [[177,179],[0,7]], 'e': [[160,176]]}
        self.tracker = PatchTracker(self.cfg)

    def frame(self, hue, lo=0, hi=320):
        hsv = np.full((240,320,3), (0,0,200), np.uint8)
        hsv[:,lo:hi] = (hue,165,180)
        return analyze(cv2.cvtColor(hsv,cv2.COLOR_HSV2BGR), self.cfg)

    def feed(self,*frames):
        return [x for x in map(self.tracker.update, frames) if x]

    def test_shared_footprint_across_unlabelled_band(self):
        a,gap,b = map(self.frame,[100,102,104])
        self.assertEqual(self.feed(*([a]*3+[gap]*8+[b]*12+[a]*4)),['a'])
        self.assertEqual(self.tracker.active,'a')

    def test_direct_change_in_either_direction(self):
        for src,dst,expected in [(100,104,'a'),(104,100,'b'),(178,176,'d')]:
            self.tracker=PatchTracker(self.cfg)
            self.assertEqual(self.feed(*([self.frame(src)]*3+[self.frame(dst)]*15)),[expected])

    def test_same_area_distinct_color_and_same_hue_disjoint_area(self):
        a,b = self.frame(100,0,125),self.frame(104,180,320)
        self.assertEqual(self.feed(a,a,a,b,b),['a'])
        self.assertEqual(self.feed(b),['b'])
        other=self.frame(56,180,320)
        self.assertEqual(self.feed(other,other,other),['c'])

    def test_clear_rearms_even_close_hue_and_preserves_three_frames(self):
        a,b,blank = self.frame(100),self.frame(104),self.frame(0,0,0)
        self.assertEqual(self.feed(*([a]*3+[b]*5+[blank]*5)),['a'])
        self.assertIsNone(self.tracker.active)
        self.assertEqual(self.feed(b,b),[])
        self.assertEqual(self.feed(b),['b'])

    def test_initial_ambiguous_frames_do_not_create_visit(self):
        a,b,unknown=map(self.frame,[100,104,102])
        self.assertFalse(self.feed(*([unknown]*6+[a,b]*5)))
        self.assertEqual(self.feed(b,b),['b'])

    def test_wide_entry_band_does_not_swallow_another_band(self):
        wide, narrow, distant = map(self.frame, [89, 99, 110])
        self.assertEqual(self.feed(*([wide]*3+[narrow]*3+[distant]*3)), ['c','a','b'])

    def test_small_shifts_do_not_move_the_reference(self):
        frames = [self.frame(h) for h in (100,102,104,106,108)]
        self.assertEqual(self.feed(*(an for an in frames for _ in range(3))), ['a','b'])

    def test_pivot_forgets_footprint_and_pending_votes(self):
        a, b = self.frame(100), self.frame(104)
        self.assertEqual(self.feed(a,a,a), ['a'])
        self.tracker.seed('a')
        self.assertFalse(self.feed(b,b))
        self.tracker.seed('a')
        self.assertEqual(self.feed(b,b,b), ['b'])
