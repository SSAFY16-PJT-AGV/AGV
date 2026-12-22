"""Local ground-plane measurement, for a single surveyed N06 approach.

The calibration binds one *front camera* outline to the measured chassis
offset. The phone image is used to survey the mat, never as that camera.
Coordinates are longitudinal and lateral chassis offsets in map millimetres.
"""
import json
from pathlib import Path

import cv2
import numpy as np


class FloorProjection:
    def __init__(self, profile, tilt):
        if (profile['view'] != 'AGV_01:J05->N06' or type(tilt) not in (int, float)
                or not abs(tilt - profile['tilt_deg']) <= 1.0):
            raise ValueError('Wrong view or camera tilt')
        # Use the team lens prior. The four ground correspondences correct the
        # remaining local scale, mount angle and camera-to-chassis translation.
        path = Path(__file__).resolve().parents[2] / 'agv/config/perception.json'
        lens = json.loads(path.read_text(encoding='utf8'))['camera_model']
        w, h = lens['size']
        self.K = np.array([[1000*lens['fx']/w, 0., 1000*lens['cx']/w],
                           [0., 1000*lens['fy']/h, 1000*lens['cy']/h], [0., 0., 1.]])
        self.D = np.array(lens['D'], dtype=float)
        if lens['model'] != 'fisheye' or self.D.shape != (4,):
            raise ValueError('Unexpected camera model')
        x, y = profile['chassis_offset_mm']
        length, width = profile['patch_mm']
        if not (80 <= x <= 420 and abs(y) <= 120 and 125 <= length <= 185 and 125 <= width <= 185):
            raise ValueError('Out of calibration bounds')
        self.length, self.width = length, width
        # Far left, far right, near right, near left in the Jetson image.
        quad = np.asarray(profile['corners_per_mille'], dtype=np.float32)
        if (quad.shape != (4, 2) or not np.all((quad > 3) & (quad < 997))
                or not cv2.isContourConvex(quad) or cv2.contourArea(quad, oriented=True) < 50000
                or quad[:2, 1].max() >= quad[2:, 1].min() or quad[0, 0] >= quad[1, 0]):
            raise ValueError('Invalid reference corners')
        ground = np.float32([[x + i*length/2, y + j*width/2]
                             for i, j in ((1,-1), (1,1), (-1,1), (-1,-1))])
        self.transform = cv2.getPerspectiveTransform(self._rays(quad), ground)
        if not np.isfinite(self.transform).all() or np.linalg.cond(self.transform) > 1e8:
            raise ValueError('Degenerate calibration')

    def _rays(self, points):
        return cv2.fisheye.undistortPoints(points.reshape(-1, 1, 2), self.K, self.D,
                                           P=self.K).reshape(-1, 2)

    def measure(self, outline):
        """Obtain offsets from current pixels. Never substitute the reference pose."""
        p = np.asarray(outline, dtype=np.float32)
        if (p.ndim != 2 or p.shape[1] != 2 or not 4 <= len(p) <= 32
                or not np.all((0 <= p) & (p <= 1000)) or cv2.contourArea(p) < 45000):
            return None
        xy = cv2.perspectiveTransform(self._rays(p).reshape(-1, 1, 2), self.transform)[:, 0, :]
        if not np.isfinite(xy).all():
            return None
        forward, lateral = xy.T
        # The near edge can leave the frame first. Both *far* corners must
        # still be in view, separated by the physical width of the patch.
        corners = [np.argmax(forward - .7*lateral), np.argmax(forward + .7*lateral)]
        left, right = xy[corners]
        dx, dy = right - left
        if np.any(p[corners] < 5) or np.any(p[corners] > 995):
            return None
        # A skewed far edge on an axis-aligned floor square gives a local
        # normal and tangent. Resolve the offset along the mat, not image axes.
        if abs(dx) > 18:
            width = float(np.hypot(dx, dy))
            if abs(width - self.width) > 16 or dy <= 0 or abs(dx) > .32 * width:
                return None
            normal = np.array([dy, -dx]) / width
            tangent = np.array([dx, dy]) / width
            forward, lateral = xy @ normal, xy @ tangent
            left, right = np.column_stack((forward, lateral))[corners]
            # A clipped near edge can be distorted at the lens periphery.
            margin = 40 if p[:, 1].max() >= 994 else 22
        else:
            if abs(dy - self.width) > 16:
                return None
            margin = 22
        if lateral.min() < left[1] - margin or lateral.max() > right[1] + margin:
            return None
        far = float((left[0] + right[0]) / 2)
        depth = far - float(forward.min())
        cropped = p[:, 1].max() >= 994
        if (forward.max() > far + 15 or depth > self.length + 20
                or depth < (self.length * .50 if cropped else self.length - 22)):
            return None
        x, y = far - self.length / 2, float((left[1] + right[1]) / 2)
        if not (80 <= x <= 420 and -120 <= y <= 120):
            return None
        return round(x), round(y)
