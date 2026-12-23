"""Stationary west-facing N06 view on physical-2, in 320x240 BGR captures.

The historical image identifies the view, not a surveyed position. The yellow
patch is under the vehicle. Only a fresh operator check can establish that
the vehicle is stopped at its centre. This module never emits a map event.
"""
import hashlib
import math
import time

import cv2
import numpy as np


WEST_REFERENCE_SHA256 = 'ffc59b8a553db26f1d3fa7d067f8a16ad2f62557bd9dc7d95a3bbb0947138e90'


def _west_stripe(ink, y, low, high):
    # At these cuts the through line must be a single stripe near the axis.
    xs = np.flatnonzero(ink[y, 116:205]) + 116
    if (not low <= len(xs) <= high or xs[-1]-xs[0]+1 != len(xs)):
        raise ValueError('ambiguous west through line')
    return .5*(xs[0]+xs[-1])


def _west_view(frame):
    gray = cv2.GaussianBlur(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (3, 3), 0)
    light = float(np.median(gray[75:238, 60:276]))
    if not 110 <= light <= 235:
        raise ValueError('unusable west floor exposure')
    ink = gray < .72*light
    far = _west_stripe(ink, 88, 7, 15)
    near = _west_stripe(ink, 220, 21, 36)
    if abs(far-near) > 12 or max(abs(near-160), abs(far-160)) > 28:
        raise ValueError('west through line not aligned')

    # Use relative cuts so centring the vehicle better than in the photograph
    # does not move the branch to the wrong side of the measured stripe.
    axis = np.rint(near+(far-near)*(220-np.arange(240))/132.).astype(int)
    floor = ink[np.arange(240)[:, None], axis[:, None]+np.arange(-100, 111)]
    if (not floor[55:238, 99:102].all() or floor[92:238, :76].mean() > .01
            or floor[170:238, 124:].mean() > .01):
        raise ValueError('interrupted west stripe or unexpected branch')
    width = np.argmax(~floor[72:238, 99::-1], axis=1)
    if np.max(np.abs(width-.066*np.arange(72, 238))) > 5:
        raise ValueError('unexpected through-line profile')

    # Check the curved, connected right arm of J06, including its separation
    # from the straight ahead route. A horizontal tee alone cannot qualify.
    _, components = cv2.connectedComponents(floor[90:170].astype(np.uint8))
    arm = components[:, 120:205] == components[60, 100]
    if not arm.any(axis=0).all():
        raise ValueError('missing or disconnected J06 arm')
    top = np.argmax(arm, axis=0)+90
    bottom = 169-np.argmax(arm[::-1], axis=0)
    centres = .5*(top+bottom)
    j06_y = float(np.median(centres[-20:]))
    if (not 97 <= j06_y <= 125 or not 18 <= centres[0]-j06_y <= 45
            or not 3 <= float(np.median(bottom[-20:]-top[-20:]+1)) <= 10
            or np.max(np.abs(np.diff(centres))) > 4):
        raise ValueError('wrong J06 curve')

    # Only the distant red patch beside both sides of the projected stem.
    # Require a dark stripe between the two red regions at the same rows.
    h, s, v = cv2.split(cv2.cvtColor(frame[43:55], cv2.COLOR_BGR2HSV))
    red = ((h <= 10) | (h >= 170)) & (s >= 80) & (v >= 90)
    bands = red[np.arange(12)[:, None], axis[43:55, None]+np.arange(-25, 26)]
    counts = np.stack([bands[:, :21].sum(1), bands[:, 30:].sum(1)], axis=1)
    rows = np.flatnonzero((counts.min(1) >= 8) & floor[43:55, 99:102].all(1))
    if len(rows) < 3 or rows[-1]-rows[0]+1 > len(rows)+1:
        raise ValueError('red patch absent beside west line')
    return dict(stripe_x=float(near), far_x=float(far), j06_y=j06_y,
                red_y=float(43+np.median(rows))), centres, gray[64:238, 66:306]


class WestStopProof:
    """One local confirmation, up to 60 s of consecutive valid observations.

    Supply confirmed_at and capture times from this process's monotonic clock.
    Return None for four frames, then measurements on each new capture.
    Any failure latches. Recheck position and construct a new instance.
    """
    def __init__(self, reference_jpeg_bytes, operator_confirmed, confirmed_at):
        if (operator_confirmed is not True or type(confirmed_at) is not float
                or not math.isfinite(confirmed_at) or confirmed_at < 0.
                or not 0. <= time.monotonic()-confirmed_at < 60.
                or type(reference_jpeg_bytes) is not bytes
                or hashlib.sha256(reference_jpeg_bytes).hexdigest() != WEST_REFERENCE_SHA256):
            raise ValueError('fresh local N06 confirmation and west reference required')
        image = cv2.imdecode(np.frombuffer(reference_jpeg_bytes, np.uint8), cv2.IMREAD_COLOR)
        self._reference, self._curve, _ = _west_view(image)
        self._seen = {self._signature(image)}
        self._confirmed = confirmed_at
        self._last = self._anchor = None
        self._failed = False

    @staticmethod
    def _signature(frame):
        return hashlib.sha256(frame[90:238, 105:290].tobytes()).digest()

    def observe(self, frame, captured_monotonic_float):
        stamp = captured_monotonic_float
        if self._failed:
            raise ValueError('new west confirmation required')
        self._failed = True
        if (type(stamp) is not float or not math.isfinite(stamp)
                or stamp < self._confirmed or not 0. <= time.monotonic()-stamp < .15
                or (self._last is not None and not 0. < stamp-self._last < .15)):
            raise ValueError('stale or discontinuous west capture')
        if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8
                or frame.shape != (240, 320, 3)):
            raise ValueError('invalid west BGR capture')
        signature = self._signature(frame)
        if signature in self._seen:
            raise ValueError('duplicate west floor frame')
        values, curve, gray = _west_view(frame)
        dy = values['j06_y']-self._reference['j06_y']
        if (np.max(np.abs(curve-self._curve-dy)) > 8
                or abs(values['red_y']-self._reference['red_y']) > 5):
            raise ValueError('wrong west reference geometry')
        if self._anchor is None:
            self._anchor = values.copy(), gray
        first, background = self._anchor
        score = cv2.matchTemplate(gray, background, cv2.TM_CCOEFF_NORMED)[0, 0]
        if (not score >= .975 or any(abs(values[k]-first[k]) > 1.5 for k in first)):
            raise ValueError('west floor moved')
        now = time.monotonic()
        if not 0. <= now-stamp < .15 or not 0. <= now-self._confirmed < 60.:
            raise ValueError('expired west confirmation or capture')
        self._seen.add(signature)
        self._last, self._failed = stamp, False
        count = len(self._seen)-1
        if count < 5:
            return None
        return dict(values, observed_at=stamp, stable_frames=count,
                    reference_sha256=WEST_REFERENCE_SHA256)
