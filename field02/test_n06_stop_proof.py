"""Offline checks using the local 28 stop photograph. Never open a camera."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from agv.nav.navigator import ConfirmedStart
from field02 import n06_stop_proof as stop


TRIAL = 'e48b1cac46ce55ab98d03f7f16bf2652'
PHOTO = Path(__file__).resolve().parents[1]/'.field'/'02'/'trials'/TRIAL/'last.jpg'


class TestN06Proof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not PHOTO.is_file():
            raise unittest.SkipTest('local N06 trial 28 photograph unavailable')
        cls.jpeg = PHOTO.read_bytes()
        cls.image = cv2.imdecode(np.frombuffer(cls.jpeg, np.uint8), cv2.IMREAD_COLOR)

    def setUp(self):
        self.now = 100.
        clock = patch.object(stop, 'time', SimpleNamespace(monotonic=lambda: self.now))
        clock.start()
        self.addCleanup(clock.stop)
        self.detector = stop.N06Proof(self.jpeg, TRIAL, True)
        self.random = np.random.RandomState(41)

    def frame(self, dx=0., dy=0., brightness=0):
        # Distinct simulated captures with small sensor noise.
        frame = cv2.warpAffine(self.image, np.float32([[1, 0, dx], [0, 1, dy]]),
                               (320, 240), borderMode=cv2.BORDER_REPLICATE)
        noise = self.random.randint(-3, 4, frame.shape).astype(np.int16)
        return np.clip(frame.astype(np.int16)+noise+brightness, 0, 255).astype(np.uint8)

    def observe(self, frame):
        self.now += .04
        return self.detector.observe(frame, self.now)

    def warm(self):
        for _ in range(4):
            self.assertIsNone(self.observe(self.frame()))
        proof = self.observe(self.frame())
        self.assertIs(type(proof), ConfirmedStart)
        return proof

    def test_live_capture_time_and_continuous_refresh(self):
        proof = self.warm()
        self.assertEqual(proof, ConfirmedStart('physical-2', 'N06', 'E7~r', TRIAL,
                                               stop.N06_REFERENCE_SHA256, True, True, True, self.now))
        for _ in range(6):
            newer = self.observe(self.frame(brightness=4))
            self.assertGreater(newer.observed_at, proof.observed_at)
            self.assertEqual(proof[:-1], newer[:-1])
            proof = newer

    def test_bound_reference_and_explicit_confirmation(self):
        for reference, trial, confirmed in (
                (self.jpeg, TRIAL, False), (self.jpeg, TRIAL, 1),
                (self.jpeg, 'N06', True), (self.jpeg[:-1], TRIAL, True),
                (cv2.imencode('.jpg', self.frame())[1].tobytes(), TRIAL, True)):
            with self.assertRaises(ValueError):
                stop.N06Proof(reference, trial, confirmed)

    def test_replay_is_not_a_new_stationary_capture(self):
        with self.assertRaises(ValueError):
            self.observe(self.image.copy())
        first = self.frame()
        self.assertIsNone(self.observe(first))
        self.assertIsNone(self.observe(self.frame()))
        first[:70] = 255  # only the distant background changed
        with self.assertRaises(ValueError):
            self.observe(first)
        self.warm()

    def test_small_exposure_variation_and_distant_activity(self):
        for i, level in enumerate((-8, -4, 0, 4, 8)):
            frame = self.frame(brightness=level)
            frame[:63] = i*38
            result = self.observe(frame)
        self.assertIs(type(result), ConfirmedStart)

    def test_movement_or_drift_clears_previous_proof(self):
        self.warm()
        self.observe(self.frame(dx=1))
        with self.assertRaises(ValueError):
            self.observe(self.frame(dx=2))
        self.warm()
        with self.assertRaises(ValueError):
            self.observe(self.frame(dy=3))
        self.warm()

    def test_invalid_shape_occlusion_wrong_direction_and_displacement(self):
        blocked = self.frame()
        blocked[165:207, 83:145] = 225
        for frame in (None, self.image[::2, ::2], self.image[:, :, 0],
                      self.image.astype(np.float32), cv2.flip(self.frame(), 1),
                      blocked, np.zeros_like(self.image), self.frame(dx=9), self.frame(dy=7)):
            with self.assertRaises(ValueError):
                self.observe(frame)
        self.warm()

    def test_stale_future_repeated_or_discontinuous_observation(self):
        for stamp in (100, float('nan'), float('inf'), self.now+.01, self.now-.2):
            with self.assertRaises(ValueError):
                self.detector.observe(self.frame(), stamp)
        self.warm()
        with self.assertRaises(ValueError):
            self.detector.observe(self.frame(), self.now)
        self.warm()
        self.now += .21
        with self.assertRaises(ValueError):
            self.detector.observe(self.frame(), self.now)
        self.warm()


if __name__ == '__main__':
    unittest.main()
