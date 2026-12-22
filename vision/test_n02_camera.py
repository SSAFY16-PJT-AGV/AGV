"""Synthetic N02 frames only. No camera, broker or OpenCV contrib required."""
import io
import json
import unittest
import sys
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = np = None


# Inner 4x4 bits from OpenCV DICT_4X4_50, independently of the team decoder.
BITS = {5: 0x79cd, 6: 0x9e2e, 7: 0xc4f2, 8: 0xfeda, 13: 0x2a0f,
        30: 0x4415, 31: 0x57b2, 32: 0x9ecf, 33: 0xf0cb}


def synthetic_frame():
    frame = np.full((720, 1280, 3), 255, np.uint8)
    for row, ids in enumerate(((5, 6, 7, 8, 5), (30, 31, 32, 33, 13))):
        for col, mid in enumerate(ids):
            tile = np.zeros((6, 6), np.uint8)
            bits = [int(b) for b in format(BITS[mid], '016b')]
            tile[1:5, 1:5] = np.reshape(bits, (4, 4)) * 255
            size = 36 if mid == 7 else 120
            marker = cv2.resize(np.rot90(tile, col % 4), (size, size),
                                interpolation=cv2.INTER_NEAREST)
            y = 230 + row * 265 - size // 2
            x = 160 + col * 240 - size // 2
            frame[y:y+size, x:x+size] = marker[:, :, None]
    return frame


@unittest.skipIf(np is None, 'requires NumPy and OpenCV')
class CameraTests(unittest.TestCase):
    def test_shortest_edge_including_closing_edge(self):
        from vision.n02_camera import shortest_side
        rectangle = np.array([[0, 0], [100, 0], [100, 39], [0, 39]], np.float32)
        self.assertAlmostEqual(shortest_side(rectangle), 39.)
        rectangle[3] = (3, 4)
        self.assertAlmostEqual(shortest_side(rectangle), 5.)

    def test_rotated_slots_products_duplicates_and_unrelated_marker(self):
        from vision.n02_camera import detect_markers
        hits = detect_markers(synthetic_frame())
        self.assertCountEqual([m['id'] for m in hits], [5, 5, 6, 7, 8, 30, 31, 32, 33])
        for m in hits:
            self.assertEqual(set(m), {'id', 'px'})
            self.assertIs(type(m['id']), int)
            self.assertIs(type(m['px']), float)
            self.assertAlmostEqual(m['px'], 36 if m['id'] == 7 else 120, delta=2)

    def test_empty_frame(self):
        from vision.n02_camera import detect_markers
        self.assertEqual(detect_markers(np.full((720, 1280, 3), 255, np.uint8)), [])

    def test_products_counts_duplicates_without_slots_or_stock_messages(self):
        from vision import n02_camera
        cap = Mock()
        cap.grab.side_effect = [True, False]
        cap.retrieve.return_value = (True, synthetic_frame())
        markers = [Mock(id=mid, corners=[[0, 0], [70, 0], [70, 70], [0, 70]])
                   for mid in (5, 6, 30, 30, 31, 32, 33, 34)]
        sent = []
        with patch('agv.perception.aruco.detect', return_value=markers), \
                self.assertRaisesRegex(RuntimeError, 'frame unavailable'):
            n02_camera.capture(cap, sent.append, clock=lambda: 100, products=True)
        self.assertEqual(len(sent), 1)
        frame = json.loads(sent[0])
        self.assertEqual(frame['mode'], 'products')
        self.assertEqual([m['id'] for m in frame['markers']], [30, 30, 31, 32, 33])
        with self.assertRaises(ValueError):
            n02_camera.capture(cap, sent.append, feeds=[(Mock(), Mock())], products=True)

    def test_products_rejects_calibration_modes_before_opening_camera(self):
        from vision import n02_camera
        with patch.object(cv2, 'VideoCapture') as camera, patch('sys.stderr', new=io.StringIO()):
            for args in (['--reference-out', 'empty.png'], ['--start', '--inventory-config', 'shelf.json']):
                with self.assertRaises(SystemExit):
                    n02_camera.main(['--products'] + args)
            camera.assert_not_called()

    def test_pc_camera_requires_an_explicit_index(self):
        from vision.n02_camera import camera_source

        self.assertEqual(camera_source(None, 1, windows=True), (1, 'camera1'))
        self.assertEqual(camera_source(None, 1, windows=False), ('/dev/video1', 'video1'))
        for device, index in ((None, None), (None, -1), ('/dev/video0', None)):
            with self.assertRaises(ValueError):
                camera_source(device, index, windows=True)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows camera locking')
    def test_windows_camera_lock_prevents_duplicate_publishers(self):
        from vision.n02_camera import camera_lock

        with tempfile.TemporaryDirectory() as folder:
            lock = Path(folder) / 'camera.lock'
            with camera_lock(lock, windows=True):
                with self.assertRaises(RuntimeError):
                    with camera_lock(lock, windows=True):
                        self.fail('duplicate publisher obtained the lock')
            with camera_lock(lock, windows=True):
                pass

    @unittest.skipUnless(sys.platform == 'win32', 'Windows camera backend')
    def test_windows_reference_uses_selected_usb_camera_and_existing_calibration(self):
        from vision import n02_camera

        capture = Mock()
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(n02_camera.tempfile, 'gettempdir', return_value=folder), \
                patch.object(cv2, 'VideoCapture', return_value=capture) as camera, \
                patch.object(n02_camera, 'save_reference') as reference, \
                patch.object(n02_camera, 'make_sender') as sender:
            output = Path(folder) / 'empty.png'
            n02_camera.main(['--camera-index', '1', '--windows-backend', 'msmf',
                             '--reference-out', str(output)])
        camera.assert_called_once_with(1, cv2.CAP_MSMF)
        reference.assert_called_once_with(capture, output)
        capture.release.assert_called_once()
        sender.assert_not_called()
