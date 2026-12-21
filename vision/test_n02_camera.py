"""Synthetic N02 frames only. No camera, broker or OpenCV contrib required."""
import unittest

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
