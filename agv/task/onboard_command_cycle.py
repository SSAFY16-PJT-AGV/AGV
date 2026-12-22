"""Stateful server-command sequencing for explicitly supplied arm stages.

This does not provide a hardware backend, calibration, or physical validation.
The injected stage must command and verify its own bounded action; returning
``observed`` is only that stage's report. Use one shared servo owner for all
pose and grip operations before connecting any physical implementation.
"""
import threading
import time


class OnboardCommandCycle(object):
    PICK = ('verify_empty', 'raise_clearance', 'find_target', 'align', 'approach',
            'close', 'lift', 'verify_lift')
    PLACE = ('verify_held', 'lower', 'verify_support', 'release', 'retreat', 'verify_release')

    def __init__(self, run_stage, frame_timeout=1.0, clock=time.monotonic, sleep=time.sleep, search_target=False):
        self._search = search_target is True
        if not all(callable(f) for f in (run_stage, clock, sleep)) or not 0 < frame_timeout <= 2:
            raise ValueError('stage callback and bounded frame timeout required')
        self._run = run_stage
        self._frame_timeout = float(frame_timeout)
        self._clock, self._sleep = clock, sleep
        self._lock = threading.Lock()
        self.state = 'empty'
        self.last_stage = None

    def __call__(self, cmd, sample):
        if not self._lock.acquire(False):
            return False, 'arm_state_unknown'
        try:
            op = cmd.get('op') if isinstance(cmd, dict) else None
            slot = cmd.get('slot') if isinstance(cmd, dict) else None
            latest = sample.get('latest_frame') if isinstance(sample, dict) else None
            expected = 'empty' if op == 'pick' else 'held' if op == 'place' else None
            if (expected is None or self.state != expected or type(slot) is not int or slot < 1 or
                    not callable(latest) or type(sample.get('sequence')) is not int):
                self.state = 'unknown'
                return False, 'arm_state_unknown'
            self.state = 'running'
            stages = self.PICK if op == 'pick' else self.PLACE
            if op == 'pick' and self._search:
                stages = ('search_target',) + stages
            current = sample
            cancelled = sample.get('cancelled', lambda: False)
            for index, name in enumerate(stages):
                if index:
                    deadline = self._clock() + self._frame_timeout
                    while True:
                        if cancelled():
                            self.state = 'unknown'
                            return False, 'arm_state_unknown'
                        newer = latest()
                        if (isinstance(newer, dict) and type(newer.get('sequence')) is int and
                                newer['sequence'] > current['sequence']):
                            newer['latest_frame'] = latest
                            current = newer
                            break
                        if self._clock() >= deadline:
                            self.state = 'unknown'
                            return False, 'arm_state_unknown'
                        self._sleep(.02)
                if cancelled():
                    self.state = 'unknown'
                    return False, 'arm_state_unknown'
                self.last_stage = name
                result = self._run(name, dict(cmd), dict(current))
                if cancelled():
                    self.state = 'unknown'
                    return False, 'arm_state_unknown'
                if ('shelf' in cmd and name in ('verify_lift', 'verify_release') and
                        (not isinstance(result, dict) or result.get('independently_confirmed') is not True)):
                    self.state = 'unknown'
                    return False, 'arm_state_unknown'
                if not isinstance(result, dict) or result.get('status') != 'observed':
                    self.state = 'unknown'
                    return False, 'arm_state_unknown'
            self.state = 'held' if op == 'pick' else 'empty'
            return True, None
        except Exception:
            self.state = 'unknown'
            return False, 'arm_state_unknown'
        finally:
            self._lock.release()
