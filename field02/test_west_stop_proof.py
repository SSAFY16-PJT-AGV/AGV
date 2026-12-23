"""Offline simulated BGR captures around the local historical west view."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from field02 import west_stop_proof as west


PHOTO = (Path(__file__).resolve().parents[1]/'.field'/'02'/'trials'
         /'911ee2b117244195ac96168f15ac4eec'/'last.jpg')


class TestWestProof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not PHOTO.is_file():
            raise unittest.SkipTest('local west reference unavailable')
        cls.jpeg = PHOTO.read_bytes()
        cls.image = cv2.imdecode(np.frombuffer(cls.jpeg, np.uint8), cv2.IMREAD_COLOR)

    def setUp(self):
        self.now = 200.
        clock = patch.object(west, 'time', SimpleNamespace(monotonic=lambda: self.now))
        clock.start()
        self.addCleanup(clock.stop)
        self.random = np.random.RandomState(14)
        self.proof = west.WestStopProof(self.jpeg, True, self.now)

    def frame(self, dx=0., dy=0., brightness=0):
        matrix = np.float32([[1, 0, dx], [0, 1, dy]])
        frame = cv2.warpAffine(self.image, matrix, (320, 240), borderMode=cv2.BORDER_REPLICATE)
        noise = self.random.randint(-3, 4, frame.shape).astype(np.int16)
        return np.clip(frame.astype(np.int16)+noise+brightness, 0, 255).astype(np.uint8)

    def observe(self, frame):
        self.now += .04
        return self.proof.observe(frame, self.now)

    def test_five_stationary_captures_and_refresh(self):
        for i in range(6):
            frame = self.frame(brightness=3*i-7)
            frame[:34] = i*40
            result = self.observe(frame)
            if i < 4:
                self.assertIsNone(result)
                continue
            self.assertEqual(result['observed_at'], self.now)
            self.assertEqual(result['stable_frames'], i+1)
            self.assertEqual(result['reference_sha256'], west.WEST_REFERENCE_SHA256)
            self.assertAlmostEqual(result['stripe_x'], 178., delta=1.)
            self.assertAlmostEqual(result['far_x'], 185., delta=1.)
            self.assertAlmostEqual(result['red_y'], 50.5, delta=1.)
            self.assertAlmostEqual(result['j06_y'], 110., delta=1.)

    def test_centred_axis_can_differ_from_reference(self):
        for _ in range(5):
            result = self.observe(self.frame(dx=-21))
        self.assertAlmostEqual(result['stripe_x'], 157., delta=1.)
        self.assertNotIn('position', result)

    def test_exact_reference_and_local_confirmation(self):
        for jpeg, consent, stamp in (
                (self.jpeg, False, self.now), (self.jpeg, 1, self.now),
                (self.jpeg, True, self.now+.01), (self.jpeg, True, self.now-60.),
                (self.jpeg, True, float('nan')), (self.jpeg[:-1], True, self.now)):
            with self.assertRaises(ValueError):
                west.WestStopProof(jpeg, consent, stamp)

    def test_confirmation_expires_even_if_view_remains_stationary(self):
        self.now += 59.75
        for _ in range(5):
            result = self.observe(self.frame())
        self.assertIsNotNone(result)
        self.now += .02
        with self.assertRaises(ValueError):
            self.observe(self.frame())

    def test_discontinuous_invalid_or_expired_capture_latches(self):
        for offset in (-.2, -.01, .01, float('nan'), float('inf')):
            proof = west.WestStopProof(self.jpeg, True, self.now)
            with self.assertRaises(ValueError):
                proof.observe(self.frame(), self.now+offset)
            with self.assertRaises(ValueError):
                proof.observe(self.frame(), self.now)
        for dt in (0., .16):
            proof = west.WestStopProof(self.jpeg, True, self.now)
            self.assertIsNone(proof.observe(self.frame(), self.now))
            self.now += dt
            with self.assertRaises(ValueError):
                proof.observe(self.frame(), self.now)

    def test_duplicates_including_replayed_reference(self):
        with self.assertRaises(ValueError):
            self.observe(self.image.copy())
        self.proof = west.WestStopProof(self.jpeg, True, self.now)
        first = self.frame()
        self.observe(first)
        self.observe(self.frame())
        first[:32] = 255
        with self.assertRaises(ValueError):
            self.observe(first)

    def test_motion_and_gradual_drift_do_not_refresh(self):
        for dx, dy in ((3, 0), (0, 3), (-2, 0)):
            self.proof = west.WestStopProof(self.jpeg, True, self.now)
            for _ in range(5):
                self.observe(self.frame(dx=-12))
            with self.assertRaises(ValueError):
                self.observe(self.frame(dx=-12+dx, dy=dy))
            with self.assertRaises(ValueError):
                self.observe(self.frame(dx=-12))

    def test_wrong_hand_missing_red_or_interrupted_line(self):
        invalid = [None, self.image[::2, ::2], self.image.astype(np.float32),
                   self.image[:, :, 0], cv2.flip(self.frame(), 1),
                   np.zeros_like(self.image), self.frame(dx=12), self.frame(dy=9)]
        for y1, y2, x1, x2 in (
                (43, 56, 160, 185), (43, 56, 190, 215), (98, 140, 225, 320),
                (80, 140, 242, 248), (121, 129, 170, 193), (169, 178, 160, 210)):
            frame = self.frame()
            frame[y1:y2, x1:x2] = 210
            invalid.append(frame)
        for i, frame in enumerate(invalid):
            with self.subTest(i=i), self.assertRaises(ValueError):
                west.WestStopProof(self.jpeg, True, self.now).observe(frame, self.now)


if __name__ == '__main__':
    unittest.main()
