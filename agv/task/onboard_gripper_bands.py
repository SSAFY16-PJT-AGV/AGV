"""Image-space gripper-band candidates for the observed camera lighting.

ROIs and color thresholds are local calibration data, not object identity,
contact locations, depth, or a physical motion authorization.
"""
import cv2
import numpy as np

# Calibrated only for the raised pose used before approach.
RAISED_MARKER_ROI = (325, 70, 125, 150)


def _component(hsv, roi, lower, upper, extra_range=None):
    x, y, w, h = roi
    mask = cv2.inRange(hsv[y:y+h, x:x+w], lower, upper)
    if extra_range is not None:
        mask = cv2.bitwise_or(mask, cv2.inRange(hsv[y:y+h, x:x+w], *extra_range))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, _, stats, centers = cv2.connectedComponentsWithStats(mask, 8)
    found = []
    for i in range(1, n):
        bx, by, bw, bh, area = (int(v) for v in stats[i])
        if (80 <= area <= 2000 and bw >= 6 and bh >= 6 and bx > 0 and by > 0 and
                bx+bw < w and by+bh < h):
            found.append((area, [float(x+centers[i, 0]), float(y+centers[i, 1])]))
    found.sort(key=lambda value: value[0], reverse=True)
    if not found or (len(found) > 1 and found[1][0] > found[0][0] * .65):
        return None
    return found[0][1]


def _raised_marker(hsv):
    # The raised pose has a fixed camera/gripper relationship. The marker's
    # right edge varies with illumination; reflections merge on its left.
    x, y, w, h = RAISED_MARKER_ROI
    mask = cv2.inRange(hsv[y:y+h, x:x+w], (18, 40, 55), (45, 255, 255))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    found = []
    for i in range(1, n):
        bx, by, bw, bh, area = (int(v) for v in stats[i])
        right = x+bx+bw
        if not (413 <= right <= 430 and 300 <= area <= 3000 and
                120 <= y+by < 190 and 20 <= bh <= 80 and
                bx > 0 and by > 0 and bx+bw < w and by+bh < h):
            continue
        # Keep the calibrated right-hand part of the patch; merged glare on
        # the left must not drag its reference position.
        rows, cols = np.where(labels[:, 60:right-x] == i)
        if len(cols) >= 80:
            found.append([float(x+60+np.mean(cols)-4), float(y+np.mean(rows))])
    return found[0] if len(found) == 1 else None


def yellow_marker(frame, roi):
    """Detect one yellow reference in a caller-calibrated image region."""
    unknown = {'status': 'unknown', 'motion_authorized': False}
    if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8 or frame.ndim != 3 or
            frame.shape[2] != 3 or not isinstance(roi, (list, tuple)) or len(roi) != 4 or
            any(type(v) is not int for v in roi)):
        return dict(unknown, reason='invalid_input')
    x, y, w, h = roi
    if x < 0 or y < 0 or w < 20 or h < 20 or x+w > frame.shape[1] or y+h > frame.shape[0]:
        return dict(unknown, reason='invalid_region')
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    center = (_raised_marker(hsv) if tuple(roi) == RAISED_MARKER_ROI else
              _component(hsv, roi, (18, 40, 55), (45, 255, 255)))
    if center is None:
        return dict(unknown, reason='missing_or_ambiguous_band')
    return {'status': 'candidate', 'center_px': center, 'motion_authorized': False,
            'scope': '2D yellow component, not a contact point'}


def midpoint(frame, red_roi, yellow_roi):
    def unknown(reason):
        return {'status': 'unknown', 'reason': reason, 'motion_authorized': False}
    if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8 or
            frame.ndim != 3 or frame.shape[2] != 3):
        return unknown('invalid_frame')
    H, W = frame.shape[:2]
    for roi in (red_roi, yellow_roi):
        if (not isinstance(roi, (tuple, list)) or len(roi) != 4 or
                any(type(v) is not int for v in roi)):
            return unknown('invalid_region')
        x, y, w, h = roi
        if x < 0 or y < 0 or w < 20 or h < 20 or x+w > W or y+h > H:
            return unknown('invalid_region')
    rx, ry, rw, rh = red_roi
    yx, yy, yw, yh = yellow_roi
    if max(rx, yx) < min(rx+rw, yx+yw) and max(ry, yy) < min(ry+rh, yy+yh):
        return unknown('overlapping_regions')
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)

    red = _component(hsv, red_roi, (135, 55, 70), (179, 255, 255),
                     ((0, 80, 60), (12, 255, 255)))
    yellow = _component(hsv, yellow_roi, (18, 40, 55), (45, 255, 255))
    if red is None or yellow is None:
        return unknown('missing_or_ambiguous_band')
    if not 100 <= yellow[0]-red[0] <= 280 or abs(yellow[1]-red[1]) > 40:
        return unknown('invalid_pair_geometry')
    return {'status': 'candidate', 'red_px': red, 'yellow_px': yellow,
            'midpoint_px': [(red[0]+yellow[0])/2, (red[1]+yellow[1])/2],
            'motion_authorized': False, 'scope': '2D band midpoint, not contact point'}


def tilted_marker_pair(frame, pose):
    """Experimental 2D marker observation for one raised/tilted pose only."""
    def unknown(reason):
        return {'status': 'unknown', 'reason': reason, 'motion_authorized': False}
    if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8 or
            frame.shape != (360, 640, 3)):
        return unknown('invalid_frame')
    limits = ((610, 619), (363, 367), (550, 554), (460, 470), (784, 795))
    if (not isinstance(pose, (list, tuple)) or len(pose) != 5 or
            any(type(p) is not int or not lo <= p <= hi
                for p, (lo, hi) in zip(pose, limits))):
        return unknown('pose_not_calibrated')
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    red = _component(hsv, (165, 65, 90, 85), (135, 55, 70), (179, 255, 255),
                     ((0, 80, 60), (12, 255, 255)))
    # Fixed observation window for this specific pose. Use the whole mask:
    # exposure changes can split the same band into many tiny components.
    x, y, w, h = (378, 80, 54, 50)
    mask = cv2.inRange(hsv[y:y+h, x:x+w], (18, 40, 55), (45, 255, 255))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    rows, cols = np.where(mask > 0)
    if red is None or not 150 <= len(cols) <= 1800:
        return unknown('missing_or_ambiguous_band')
    yellow = [float(x+np.mean(cols)), float(y+np.mean(rows))]
    if not 390 <= yellow[0] <= 420 or not 90 <= yellow[1] <= 120:
        return unknown('missing_or_ambiguous_band')
    if not 100 <= yellow[0]-red[0] <= 280 or abs(yellow[1]-red[1]) > 40:
        return unknown('invalid_pair_geometry')
    return {'status': 'candidate', 'red_px': red, 'yellow_px': yellow,
            'midpoint_px': [(red[0]+yellow[0])/2, (red[1]+yellow[1])/2],
            'motion_authorized': False, 'scope': 'experimental 2D band midpoint, not contact point'}
