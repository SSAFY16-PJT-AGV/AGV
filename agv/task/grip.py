# -*- coding: utf-8 -*-
"""Task command to on-board frame bridge; no hardware backend is installed.

Receive frames from the existing capture loop instead of opening the camera a
second time. A backend must be supplied explicitly after calibration and
hardware ownership have been validated; the default cannot move an arm.
"""
import threading
import time


class OnboardGrip(object):
    def __init__(self, backend=None, max_age_s=0.5, cancel_event=None, require_frame=True):
        if backend is not None and not callable(backend):
            raise ValueError('backend must be callable')
        if isinstance(max_age_s, bool) or not 0 < max_age_s <= 1:
            raise ValueError('frame age limit must be between 0 and 1 second')
        self._backend = backend
        self._require_frame = require_frame
        self._max_age = float(max_age_s)
        self._lock = threading.Lock()
        self._sample = None
        self._sequence = 0
        self._cancelled = cancel_event if cancel_event is not None else threading.Event()

    def cancel_pending(self):
        self._cancelled.set()
        with self._lock:
            self._sample = None

    def offer_frame(self, frame):
        with self._lock:
            if frame is None or self._cancelled.is_set():
                self._sample = None
                return
            self._sequence += 1
            self._sample = {'frame': frame.copy(), 'received_at': time.monotonic(),
                            'sequence': self._sequence}

    def latest_frame(self):
        with self._lock:
            sample = self._sample
            if sample is None or not 0 <= time.monotonic() - sample['received_at'] <= self._max_age:
                return None
            return dict(sample, frame=sample['frame'].copy())

    def __call__(self, cmd):
        sample = self.latest_frame()
        if sample is None and self._require_frame:
            return False, 'onboard_frame_unavailable'
        if sample is None:
            sample = {}
        if self._backend is None:
            return False, 'calibration_required'
        sample['latest_frame'] = self.latest_frame
        sample['cancelled'] = self._cancelled.is_set
        try:
            return self._backend(dict(cmd), sample)
        except Exception:
            return False, 'arm_state_unknown'
