"""Post-stop image motion evidence only. No actuator, position or arrival inference."""
import math

import cv2
import numpy as np


def floor_motion(frames):
    """Check distributed, forward/backward-consistent tracks in the lower image."""
    metrics = dict(frames=len(frames), steps=[], down_px=0., reason='insufficient frames')

    def reject(reason):
        metrics['reason'] = reason
        return False, metrics

    if not 6 <= len(frames) <= 90:
        return False, metrics
    images = []
    last = histogram = None
    for stamp, frame in frames:
        if (type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0
                or (last is not None and not 0 < stamp - last <= .16)):
            return reject('invalid timing')
        if (not isinstance(frame, np.ndarray) or frame.shape != (240, 320, 3)
                or frame.dtype != np.uint8):
            return reject('invalid frame')
        gray = cv2.cvtColor(frame[76:232, 16:304], cv2.COLOR_BGR2GRAY)
        if gray.std() < 7:
            return reject('insufficient contrast')
        hist = np.bincount(gray.ravel() // 16, minlength=16) / float(gray.size)
        if histogram is not None and np.abs(hist - histogram).sum() > .70:
            return reject('scene changed')
        histogram, last = hist, stamp
        images.append(gray)
    if last - frames[0][0] < .18:
        return reject('insufficient duration')
    indices = np.linspace(0, len(images)-1, 6).round().astype(int)
    good = 0
    for i, j in zip(indices, indices[1:]):
        a, b = images[i], images[j]
        p = cv2.goodFeaturesToTrack(a, 100, .015, 8, blockSize=5)
        if p is None or len(p) < 12:
            return reject('insufficient floor features')
        settings = dict(winSize=(21, 21), maxLevel=2)
        q, ok, err = cv2.calcOpticalFlowPyrLK(a, b, p, None, **settings)
        if q is None:
            return reject('tracking failed')
        back, rev, _ = cv2.calcOpticalFlowPyrLK(b, a, q, None, **settings)
        if back is None:
            return reject('reverse tracking failed')
        p, q, back = (v.reshape(-1, 2) for v in (p, q, back))
        valid = ((ok.ravel() == 1) & (rev.ravel() == 1) & (err.ravel() < 20)
                 & (np.linalg.norm(back - p, axis=1) < 1.2)
                 & (q > 2).all(axis=1) & (q < [a.shape[1]-3, a.shape[0]-3]).all(axis=1))
        if valid.sum() < max(10, .55 * len(p)):
            return reject('lost tracks or obstruction')
        delta = q[valid] - p[valid]
        dx, dy = map(float, np.median(delta, axis=0))
        close = ((np.abs(delta[:, 0] - dx) <= max(3., abs(dy) * .8))
                 & (np.abs(delta[:, 1] - dy) <= max(2., abs(dy) * .65)))
        support = p[valid][close]
        if len(support) < max(9, .68 * len(delta)):
            return reject('inconsistent tracks')
        span = np.percentile(support, 90, axis=0) - np.percentile(support, 10, axis=0)
        if span[0] < 65 or span[1] < 32:
            return reject('localized motion')
        metrics['steps'].append(dict(dx=round(dx, 2), dy=round(dy, 2), tracks=len(support)))
        if dy < -.8 or dy > 32 or abs(dx) > max(2., .65 * dy):
            return reject('wrong direction or jump')
        if dy >= 1.2 and np.mean(delta[:, 1] > .6) >= .7:
            good += 1
        metrics['down_px'] += dy
    metrics['down_px'] = round(metrics['down_px'], 2)
    if good < 4 or metrics['down_px'] < 9.:
        return reject('no sustained downward motion')
    metrics['reason'] = 'consistent downward floor tracks'
    return True, metrics
