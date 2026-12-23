"""Supervised, non-gripping preparation with a verified return to driving pose."""
import logging
import threading
import time

from ..slot_map import SlotMap


def validate_preparation(order, navmap, session, driver):
    action = order['action_at_end']
    if (set(action) != {'type', 'robot_session', 'shelf', 'slot'} or
            action['robot_session'] != session):
        raise ValueError('invalid preparation or stale receiver session')
    shelf, slot = action['shelf'], action['slot']
    slots = SlotMap(navmap)
    end = slots.destination(shelf, slot)
    if order['nodes'][-2:] != [shelf, end]:
        raise ValueError('preparation must end at the selected shelf')
    if driver is None or not driver.supports(shelf, slot):
        raise ValueError('slot preparation disabled or not taught')
    if driver.matches_layout(slots, shelf) is not True:
        raise ValueError('shelf layout changed since pose verification')


class Preparation:
    """One arm cycle. Keep MQTT and chassis supervision in the receiver thread."""

    def __init__(self, driver, action, permitted):
        self.driver, self.permitted = driver, permitted
        self.shelf, self.slot = action['shelf'], action['slot']
        self.phase = 'positioning'
        self._cancelled = threading.Event()
        self._reached = threading.Event()
        self._worker = None
        self._verified = False
        self._heartbeat = time.monotonic()
        self._deadline = self._heartbeat + 62.

    def info(self):
        return dict(action='prepare_pick', shelf=self.shelf, slot=self.slot, phase=self.phase)

    def _live(self):
        if self._cancelled.is_set() or self.permitted() is not True:
            return False
        # A connection lock may have blocked this call.
        now = time.monotonic()
        return not self._cancelled.is_set() and now < self._deadline and now - self._heartbeat < .5

    def _move(self):
        try:
            self._verified = self.driver.move(self.shelf, self.slot, self._live, self._reached.set) is True
        except Exception as exc:
            logging.getLogger(__name__).error('Preparation %s/%s failed: %s', self.shelf, self.slot, exc)

    def cancel(self):
        self._cancelled.set()

    def wait(self):
        if self._worker is not None:
            self._worker.join()

    def step(self):
        if self.phase not in ('positioning', 'returning'):
            return
        if not self._live():
            self.cancel()
            self.phase = 'pose_failed'
            return
        self._heartbeat = time.monotonic()
        if self._worker is None:
            self._worker = threading.Thread(target=self._move, daemon=True)
            self._worker.start()
        elif not self._worker.is_alive():
            completed = self._verified and self._reached.is_set() and self._live()
            self.phase = 'drive_ready' if completed else 'pose_failed'
        elif self._reached.is_set():
            self.phase = 'returning'
