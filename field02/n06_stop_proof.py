"""Verify the stationary east-facing floor view recorded at the 28th stop.

The caller supplies fresh BGR captures and separately verifies the operator's
arrival record. The hidden yellow patch is never replayed as a map event.
"""
import hashlib
import math
import re
import time

import cv2
import numpy as np

from agv.nav.navigator import ConfirmedStart


N06_REFERENCE_SHA256 = 'd96662f3838e0eba670d343e72beaa17ecf37455ba596385cddb26874ffc334b'


def _n06_span(line, minimum, maximum):
    pixels = np.flatnonzero(line)
    if (not minimum <= len(pixels) <= maximum
            or pixels[-1]-pixels[0]+1 > len(pixels)+1):
        raise ValueError('missing or ambiguous N06 curve')
    return float(pixels[0]), float(pixels[-1])


def _n06_floor(frame):
    # Exclude people and furniture beyond the mat. The near field contains
    # the left bend and the whole vertical stem but no visible yellow square.
    roi = frame[108:240, 28:308]
    grey = cv2.GaussianBlur(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY), (3, 3), 0)
    light = float(np.median(grey[:, 140:240]))
    if not 95 <= light <= 232:
        raise ValueError('N06 floor exposure changed')
    ink = grey < .68*light
    # Measure both edges of the same black stripe. The first four cuts are
    # vertical across the bend. The rest cross the near longitudinal stem.
    spans = [_n06_span(ink[:, x-28], 5, 27) for x in (36, 52, 68, 80)]
    spans += [_n06_span(ink[y-108], 14, 42) for y in range(148, 239, 8)]
    return np.asarray(spans), ink, grey


def _n06_compare(current, prior, reference=False):
    spans, ink, grey = current
    former, old_ink, old_grey = prior
    delta = np.abs(spans-former)
    changed = np.count_nonzero(ink ^ old_ink) / float(np.count_nonzero(ink | old_ink))
    score = cv2.matchTemplate(grey, old_grey, cv2.TM_CCOEFF_NORMED)[0, 0]
    if (delta.max() > (6 if reference else 3)
            or delta.mean() > (3. if reference else 1.35)
            or changed > (.22 if reference else .13)
            or not score >= (.90 if reference else .965)):
        raise ValueError('N06 reference mismatch' if reference else 'N06 floor moved')


class N06Proof:
    """Return None for four warm-up frames, then a fresh proof on each frame.

    Every invalid observation breaks continuity and raises ValueError. A prior
    navigator must not be refreshed across a failed observation.
    """
    def __init__(self, reference_jpeg_bytes, trial_id, operator_confirmed):
        if (operator_confirmed is not True or type(trial_id) is not str
                or not re.fullmatch('[0-9a-f]{32}', trial_id)
                or type(reference_jpeg_bytes) is not bytes
                or hashlib.sha256(reference_jpeg_bytes).hexdigest() != N06_REFERENCE_SHA256):
            raise ValueError('unconfirmed N06 stop or wrong reference')
        image = cv2.imdecode(np.frombuffer(reference_jpeg_bytes, np.uint8), cv2.IMREAD_COLOR)
        if image is None or image.shape != (240, 320, 3):
            raise ValueError('invalid N06 reference geometry')
        self._trial_id = trial_id
        self._reference = _n06_floor(image)
        self._seen = {self._fingerprint(image)}
        self._clear()

    @staticmethod
    def _fingerprint(frame):
        return hashlib.sha256(frame[108:, 28:308].tobytes()).digest()

    def _clear(self):
        self._anchor = self._previous = self._stamp = None
        self._count = 0

    def observe(self, frame, captured_monotonic_float):
        stamp = captured_monotonic_float
        try:
            if (type(stamp) is not float or not math.isfinite(stamp) or stamp < 0.
                    or not 0. <= time.monotonic()-stamp < .15
                    or (self._stamp is not None and not 0. < stamp-self._stamp < .15)):
                raise ValueError('stale or discontinuous N06 camera time')
            if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8
                    or frame.shape != (240, 320, 3)):
                raise ValueError('invalid N06 BGR frame')
            signature = self._fingerprint(frame)
            if signature in self._seen:
                raise ValueError('repeated N06 floor frame')
            current = _n06_floor(frame)
            _n06_compare(current, self._reference, reference=True)
            if self._anchor is None:
                self._anchor = current
            else:
                _n06_compare(current, self._anchor)
                _n06_compare(current, self._previous)
            if not 0. <= time.monotonic()-stamp < .15:
                raise ValueError('N06 image expired during verification')
            self._seen.add(signature)
            self._stamp, self._previous = stamp, current
            self._count += 1
            if self._count < 5:
                return None
            return ConfirmedStart('physical-2', 'N06', 'E7~r', self._trial_id,
                                  N06_REFERENCE_SHA256, True, True, True, stamp)
        except Exception:
            self._clear()
            raise
