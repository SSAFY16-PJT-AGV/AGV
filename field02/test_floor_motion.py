"""Only synthetic images and simulated timestamps."""
import json
import unittest

import cv2
import numpy as np

from field02.floor_motion import floor_motion


def sequence(x=0, y=3, jitter=False):
    rng = np.random.RandomState(42)
    floor = np.full((360, 440, 3), 185, dtype=np.uint8)
    for px, py, shade in rng.randint(0, [440, 360, 140], size=(500, 3)):
        cv2.circle(floor, (int(px), int(py)), 3, (int(shade),)*3, -1)
    floor[:, 210:230] = 25
    for i in range(11):
        offset = (i % 2) * 2 if jitter else 0
        left, top = 60 - x*i, 60 - y*i - offset
        yield i * .05, floor[top:top+240, left:left+320].copy()


class TestFloorMotion(unittest.TestCase):
    def check(self, frames, expected):
        result, metrics = floor_motion(list(frames))
        self.assertIs(result, expected, metrics)
        json.dumps(metrics, allow_nan=False)
        return metrics

    def test_motion(self):
        self.assertAlmostEqual(self.check(sequence(), True)['down_px'], 30, delta=1)

    def test_stationary_jitter_lateral_reverse(self):
        for x, y, jitter in [(0, 0, False), (0, 0, True), (3, 0, False), (0, -2, False)]:
            self.check(sequence(x, y, jitter), False)

    def test_featureless_stripe(self):
        frames = list(sequence())
        for _, img in frames:
            img[:] = 180
            img[:, 150:170] = 20
        self.check(frames, False)

    def test_occlusion_including_between_tracking_samples(self):
        for index in (4, 5):
            frames = list(sequence())
            frames[index][1][:, :220] = 0
            self.check(frames, False)

    def test_timing_and_invalid_image(self):
        frames = list(sequence())
        self.check(frames[:4], False)
        self.check(frames[:4]+frames[7:], False)
        self.check(frames[::-1], False)
        self.check(frames[:-1]+[(.5, None)], False)


if __name__ == '__main__':
    unittest.main()
