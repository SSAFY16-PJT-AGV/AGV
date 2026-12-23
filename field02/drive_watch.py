"""Single accepted physical-2 order. The caller owns camera and order validation.

Create immediately after acceptance, send once per fresh camera tick, and
close in finally before stopping MQTT. No reconnect or command replay.
"""
import atexit
import math
from numbers import Real
import sys
import threading
import time


class DriveWatch(object):
    GAP = .15
    PIVOT = (-.22, .22)

    def __init__(self, motors, link, ctl, seconds=30.):
        self.motors, self.link, self.ctl = motors, link, ctl
        self.done = threading.Event()
        self.reason = None
        self._state = threading.RLock()
        self._sending = threading.Lock()
        self.start = self.last = time.monotonic()
        self._pivot_at = None
        self._pivot_used = False
        self.watch = threading.Thread(target=self._observe, daemon=True)
        try:
            if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds <= 0:
                raise ValueError('invalid drive deadline')
            self.seconds = seconds
            self._epoch = self._generation()
            self.check()
            self.watch.start()
            atexit.register(self.close)
        except BaseException:
            self._stop('drive initialization failed')
            raise

    def _generation(self):
        # MqttLink.disconnect_generation() acquires the MQTT lock. A callback
        # can hold it while awaiting PUBACK. Read the counters directly and
        # consult the callback's sticky, lock-independent event on every tick.
        link = self.link
        if hasattr(link, '_disconnect_generation'):
            lost = link._disconnect_generation
        else:
            lost = link.disconnect_generation()  # simple lock-free adapters
        generation = getattr(link, '_connection_generation', lost)
        if any(type(n) is not int or n < 0 for n in (lost, generation)):
            raise RuntimeError('invalid link generation')
        return lost, generation

    def _fault(self):
        if self.done.is_set():
            return self.reason or 'drive closed'
        with self._state:
            now = time.monotonic()
            last, pivot_at = self.last, self._pivot_at
        if not 0 <= now-self.start < self.seconds:
            return 'drive deadline'
        if not 0 <= now-last < self.GAP:
            return 'camera dispatch gap'
        if pivot_at is not None and not 0 <= now-pivot_at < 8.:
            return 'pivot deadline'
        if sys.is_finalizing() or not threading.main_thread().is_alive():
            return 'drive shutdown'
        link, ctl = self.link, self.ctl
        if (link.connected is not True or link.disconnect_pending()
                or getattr(ctl, '_strict_disconnect_latched', False)
                or self._generation() != self._epoch
                or getattr(ctl, '_seen_disconnect_generation', self._epoch[0]) != self._epoch[0]):
            return 'drive link lost'
        if link.hold_ready is not True or ctl._route_hold or getattr(link, '_route_holds', None):
            return 'drive hold'
        if ctl.error is not None or ctl.rejected is not None:
            return 'drive controller rejected or failed'
        runner = getattr(ctl, 'runner', None)
        if runner is not None and runner.stall.stalled:
            return 'drive stall'
        return None

    def _stop(self, reason):
        # Do not wait for a blocked motor write or any MQTT lock. A write
        # returning after this brake must call stop again in its own thread.
        with self._state:
            if not self.done.is_set():
                self.reason = reason
                self.done.set()
        self.motors.stop()

    def check(self):
        """Raise on any latched failure without renewing the dispatch clock."""
        try:
            fault = self._fault()
        except Exception:
            fault = 'drive supervision failed'
        if fault:
            self._stop(fault)
            raise RuntimeError(self.reason)

    def _observe(self):
        while not self.done.wait(.005):
            try:
                self.check()
            except RuntimeError:
                return

    def _validate(self, left, right):
        if not all(isinstance(v, Real) and not isinstance(v, bool) and math.isfinite(v)
                   for v in (left, right)):
            raise RuntimeError('invalid drive output')
        pair = float(left), float(right)
        if pair == (0., 0.):
            return pair
        if pair == self.PIVOT:
            if self._pivot_used and self._pivot_at is None:
                raise RuntimeError('pivot restart forbidden')
        elif not (.10 <= left <= .45 and .10 <= right <= .45 and abs(left-right) <= .28):
            raise RuntimeError('unsafe drive output')
        runner = getattr(self.ctl, 'runner', None)
        if runner is not None and (runner.stall.boost != 1. or pair != tuple(runner._sent)):
            raise RuntimeError('boosted or changed drive output')
        return pair

    def send(self, left, right):
        if not self._sending.acquire(False):
            self._stop('concurrent drive dispatch')
            raise RuntimeError(self.reason)
        try:
            self.check()
            pair = self._validate(left, right)
            with self._state:
                dispatch = time.monotonic()
                if pair == self.PIVOT and self._pivot_at is None:
                    self._pivot_at = dispatch
                    self._pivot_used = True
            self.check()
            if pair == (0., 0.):
                self.motors.stop()
            else:
                self.motors.set(*pair)
            # The old clock remains live throughout the write. A slow adapter
            # cannot revive an expired command by returning successfully.
            self.check()
            with self._state:
                self.last = dispatch
                if pair != self.PIVOT:
                    self._pivot_at = None
            self.check()
        except BaseException as exc:
            self._stop(str(exc) if isinstance(exc, RuntimeError) else 'drive dispatch failed')
            raise
        finally:
            self._sending.release()

    def close(self):
        try:
            self._stop('drive closed')
        finally:
            atexit.unregister(self.close)
            if threading.current_thread() is not self.watch:
                self.watch.join(.25)
