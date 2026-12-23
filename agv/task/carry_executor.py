"""Taught-slot tasks with operator evidence; no marker or shelf detection."""
from .model import TaskOutcome


class CarryTaskExecutor:
    report_without_shelf = True

    def __init__(self, arm, shelf_ids, arm_timeout_s=240.0, verification=None, use_frames=True):
        if not isinstance(shelf_ids, dict) or arm_timeout_s <= 0:
            raise ValueError('shelf ID map and positive arm timeout required')
        self.arm, self.shelves = arm, dict((k, list(v)) for k, v in shelf_ids.items())
        self.verification = dict(verification) if verification is not None else None
        self.use_frames = use_frames
        self.arm_timeout_s = float(arm_timeout_s)
        self.carrying = None
        self.task, self.phase = None, None
        self._t0, self._sent, self._failure_reported = None, False, False

    @property
    def busy(self):
        return self.task is not None

    def slot_ids(self, shelf):
        return list(self.shelves.get(shelf, []))

    def slot_of(self, slot_id):
        for shelf, slots in self.shelves.items():
            if slot_id in slots:
                return shelf, slots.index(slot_id) + 1
        return None

    def start(self, task, now):
        if self.busy:
            raise RuntimeError('task already running')
        self.task, self.phase, self._t0 = task, 'act', now
        self._sent, self._failure_reported = False, False

    def info(self):
        if not self.busy:
            return None
        return {'action': self.task.action, 'shelf': self.task.shelf,
                'slot': self.task.slot, 'phase': self.phase}

    def _finish(self, ok, reason):
        out = TaskOutcome(self.task, ok, reason, self.carrying, None, None)
        self.task, self.phase = None, None
        return out

    def failure_report(self):
        if (not self.busy or self.phase not in ('arm_timeout', 'arm_state_unknown') or
                self._failure_reported):
            return None
        self._failure_reported = True
        reason = 'timeout' if self.phase == 'arm_timeout' else 'arm_state_unknown'
        return TaskOutcome(self.task, False, reason, None, None, None)

    def _unknown(self, phase):
        self.phase = phase
        cancel = getattr(self.arm, 'cancel_pending', None)
        if callable(cancel):
            cancel()

    def step(self, now, frame=None):
        if not self.busy or self.phase != 'act':
            return None
        task = self.task
        ids = self.slot_ids(task.shelf)
        if (task.action not in ('load', 'unload') or type(task.slot) is not int or
                not 1 <= task.slot <= len(ids)):
            return self._finish(False, 'bad_task')
        item = task.item if task.item is not None else self.carrying
        if task.action == 'load' and self.carrying is not None:
            return self._finish(False, 'already_carrying')
        if task.action == 'unload' and (self.carrying is None or item != self.carrying):
            return self._finish(False, 'not_carrying')
        if not isinstance(item, str) or not item:
            return self._finish(False, 'bad_task')
        if self._sent and now - self._t0 > self.arm_timeout_s:
            self._unknown('arm_timeout')
            return None
        offer = getattr(self.arm, 'offer_frame', None)
        if self.use_frames and callable(offer):
            offer(frame)
        if not self._sent:
            cmd = {'op': 'pick' if task.action == 'load' else 'place',
                   'shelf': task.shelf, 'slot': task.slot,
                   'slot_id': ids[task.slot - 1], 'item': item}
            self.arm.start(cmd)
            self._sent, self._t0 = True, now
            return None
        result = self.arm.poll()
        if result is None:
            return None
        if not result.get('ok') and result.get('reason') in ('timeout', 'arm_state_unknown'):
            self._unknown('arm_timeout' if result['reason'] == 'timeout' else 'arm_state_unknown')
            return None
        if not result.get('ok'):
            return self._finish(False, result.get('reason') or 'arm_failed')
        self.carrying = item if task.action == 'load' else None
        return self._finish(True, None)
