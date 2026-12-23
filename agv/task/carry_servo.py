"""Measured carry/shelf routes over one already-owned SC servo bus.

No device is opened on import. The gripper, visual evidence, and live permit
are supplied independently by the site. This is not an emergency stop.
"""
import threading
import time

from .. import arm
from . import carry_paths
from .servo_hold import hold_current_position


class CarryServoController:
    """Controller for the server's pick/place command interface.

    gripper(action, cmd, sample, live) controls only axis 4 and must return
    True only for a completed operation. evidence(stage, cmd, sample) supplies
    independent current evidence, not an encoder-derived grasp claim. loaded_ok
    must check payload retention continuously while the arm carries an item.
    """
    requires_task_permit = True
    direct_taught_tasks = True

    def __init__(self, sdk, stop, carry, shelves, gripper, evidence, loaded_ok,
                 permitted, camera_min, clock=time.monotonic, sleep=time.sleep,
                 route_allowed=None, hold_permitted=None, servo_only=False):
        if (not isinstance(stop, threading.Event) or
                not all(callable(f) for f in (gripper, permitted, clock, sleep)) or
                type(servo_only) is not bool or
                (not servo_only and not all(callable(f) for f in (evidence, loaded_ok))) or
                (servo_only and not callable(getattr(gripper, 'held', None))) or
                type(camera_min) is not int or not 754 <= camera_min <= 758):
            raise ValueError('site gripper, independent evidence and live interlocks required')
        # Validate configurations before opening a motion path.
        carry_paths.plan(carry, shelves, 'N02', 1, 'to_grasp')
        self.sdk, self.stop = sdk, stop
        self.carry, self.shelves = carry, shelves
        self.gripper, self.evidence, self.loaded_ok = gripper, evidence, loaded_ok
        self.servo_only = servo_only
        self.permitted, self.camera_min = permitted, camera_min
        self.route_allowed = route_allowed if callable(route_allowed) else lambda cmd: False
        self.hold_permitted = hold_permitted if callable(hold_permitted) else lambda: False
        self.clock, self.sleep = clock, sleep
        self._lock = threading.Lock()
        self._unknown = False
        self._last_motion = float('-inf')
        self._task_permit = lambda: False

    @property
    def needs_task_frame(self):
        return not self.servo_only

    @property
    def task_verification(self):
        return {'method': 'servo_feedback', 'payload_confirmed': False} if self.servo_only else None

    def bind_task_permit(self, permit):
        if not callable(permit):
            raise ValueError('task motion permit must be callable')
        self._task_permit = permit

    def _live(self, sample):
        return (not self.stop.is_set() and not self.sdk.recovery_required and
                self.permitted() is True and self._task_permit() is True and
                not sample.get('cancelled', lambda: False)())

    def _read(self, axis):
        start = self.clock()
        row = self.sdk.read_axis(axis, self.clock, start + .5)
        if self.clock() > start + .5 or not isinstance(row, dict):
            raise RuntimeError('servo read unavailable')
        names = ('position', 'goal', 'speed', 'torque', 'fault', 'moving', 'drive', 'voltage')
        if any(type(row.get(k)) is not int for k in names):
            raise RuntimeError('malformed servo feedback')
        if (not 0 <= row['position'] <= 1023 or not 0 <= row['goal'] <= 1023 or
                row['torque'] != 1 or row['fault'] != 0 or row['moving'] not in (0, 1) or
                row['voltage'] <= 55 or (row['drive'] & 1023) >= 360):
            raise RuntimeError('servo state invalid')
        return row

    def _stationary(self):
        if self.sdk.recovery_required or self.stop.is_set():
            raise RuntimeError('servo recovery required')
        rows = {i: self._read(i) for i in range(1, 6)}
        if any(row['moving'] for row in rows.values()):
            raise RuntimeError('servo still moving')
        return rows

    def read_pose(self):
        rows = self._stationary()
        return {str(i): arm.raw_to_deg(rows[i]['position']) for i in (1, 5)}

    def move_pose(self, angles):
        # Existing navigation observation/drive poses must be independently
        # commissioned; never silently run an unverified transition.
        rows = self._stationary()
        for axis in (1, 5):
            key = str(axis)
            if key not in angles or abs(arm.raw_to_deg(rows[axis]['position']) - float(angles[key])) > 1.7:
                raise RuntimeError('observation or drive pose transition not commissioned')

    def _positions(self):
        rows = self._stationary()
        return {str(i): rows[i]['position'] for i in (1, 2, 3, 5)}

    def _move_axis(self, axis, target, speed, sample, loaded, cmd):
        if axis not in (1, 2, 3, 5) or speed != 150:
            raise ValueError('unsupported route axis or speed')
        if not self._live(sample):
            raise RuntimeError('motion permit withdrawn')
        baseline = self._stationary()
        start_pos = baseline[axis]['position']
        attempted = False
        try:
            if axis == 1 and baseline[5]['position'] < self.camera_min:
                raise RuntimeError('camera clearance unavailable')
            if loaded and not self._payload_ok(cmd, sample):
                raise RuntimeError('payload retention not confirmed')
            self.sdk.write_word(axis, 46, speed, self.clock, self.clock() + .5)
            if not self._live(sample):
                raise RuntimeError('motion permit withdrawn')
            attempted = True
            self.sdk.write_word(axis, 42, target, self.clock, self.clock() + .5)
            start = last = self.clock()
            best = abs(start_pos - target)
            while self.clock() - start < 8:
                self.sleep(.1)
                if not self._live(sample):
                    raise RuntimeError('motion permit withdrawn')
                if loaded and not self._payload_ok(cmd, sample):
                    raise RuntimeError('payload retention lost')
                rows = {i: self._read(i) for i in range(1, 6)}
                active = rows[axis]
                if (active['goal'] != target or active['speed'] != speed or
                        not min(start_pos, target)-8 <= active['position'] <= max(start_pos, target)+8):
                    raise RuntimeError('active servo feedback changed')
                if any(rows[i]['moving'] or rows[i]['goal'] != baseline[i]['goal'] or
                       abs(rows[i]['position'] - baseline[i]['position']) > 8
                       for i in rows if i != axis):
                    raise RuntimeError('passive servo changed')
                if axis == 1 and rows[5]['position'] < self.camera_min:
                    raise RuntimeError('camera clearance lost')
                error = abs(active['position'] - target)
                if error < best:
                    best, last = error, self.clock()
                if not active['moving'] and (error <= 3 or (error <= 8 and self.clock()-last >= 1)):
                    self._last_motion = self.clock()
                    return active['position']
                if self.clock() - last >= 1 and error > 8:
                    raise RuntimeError('servo stalled')
            raise RuntimeError('servo timeout')
        except Exception:
            if attempted:
                try:
                    if self.hold_permitted() is True:
                        held = hold_current_position(self.sdk, axis, target, clock=self.clock)
                        if held['status'] != 'goal_readback':
                            self.sdk.recovery_required = True
                    else:
                        self.sdk.recovery_required = True
                except Exception:
                    self.sdk.recovery_required = True
            raise

    def _payload_ok(self, cmd, sample):
        if self.servo_only:
            return self.gripper.held(cmd) is True
        return self.loaded_ok(cmd, sample) is True

    def _evidence(self, stage, cmd, sample):
        latest = sample.get('latest_frame')
        if not callable(latest):
            raise RuntimeError('camera stream unavailable')
        deadline = self.clock() + 1
        while self.clock() < deadline:
            if not self._live(sample):
                raise RuntimeError('motion permit withdrawn')
            frame = latest()
            if isinstance(frame, dict):
                stamp = frame.get('received_at')
                if (type(stamp) in (int, float) and self._last_motion <= stamp and
                        0 <= self.clock() - stamp <= .5):
                    request = dict(frame, latest_frame=latest,
                                   cancelled=sample.get('cancelled', lambda: False))
                    if self.evidence(stage, dict(cmd), request) is not True:
                        raise RuntimeError('independent evidence missing: ' + stage)
                    # An operator may take time to answer. Require the camera
                    # stream and live permit to remain valid after the answer.
                    if not self._live(sample):
                        raise RuntimeError('motion permit withdrawn')
                    current = latest()
                    now = self.clock()
                    if (isinstance(current, dict) and
                            type(current.get('received_at')) in (int, float) and
                            self._last_motion <= current['received_at'] <= now and
                            now - current['received_at'] <= .5):
                        return
                    raise RuntimeError('camera stream unavailable after evidence: ' + stage)
            self.sleep(.02)
        raise RuntimeError('fresh camera evidence unavailable: ' + stage)

    def _route(self, cmd, direction, sample, loaded):
        route = carry_paths.plan(self.carry, self.shelves, cmd['shelf'], cmd['slot'], direction)

        def move(axis, target, speed):
            observed = self._move_axis(axis, target, speed, sample, loaded, cmd)
            if not self.servo_only and cmd['op'] == 'pick' and direction == 'to_carry' and axis == 2:
                # Confirm the lifted item before the base turns away.
                self._evidence('lifted', cmd, sample)
            return observed

        return carry_paths.execute(route, self._positions,
            move,
            lambda: self._live(sample), enabled=True,
            camera_clearance=lambda position, unused: position >= self.camera_min)

    def run_command(self, cmd, sample):
        if not self._lock.acquire(False):
            return False, 'arm_state_unknown'
        try:
            if self._unknown or not isinstance(cmd, dict) or cmd.get('op') not in ('pick', 'place'):
                return False, 'arm_state_unknown'
            op = cmd['op']
            # Preflight both routes before any movement.
            outward = carry_paths.plan(self.carry, self.shelves, cmd['shelf'], cmd['slot'], 'to_grasp')
            carry_paths.plan(self.carry, self.shelves, cmd['shelf'], cmd['slot'], 'to_carry')
            if self.route_allowed(cmd) is not True:
                return False, 'calibration_required'
            # Resolve an item profile before moving to a shelf. Some injected
            # grippers perform their own validation; physical profiles expose
            # validate() so missing calibration cannot strand the arm there.
            validate = getattr(self.gripper, 'validate', None)
            if callable(validate) and validate(cmd) is not True:
                return False, 'calibration_required'
            if not self.servo_only:
                self._evidence('empty' if op == 'pick' else 'held', cmd, sample)
                self._evidence('path_clear', cmd, sample)
            if op == 'pick':
                pos = self._positions()
                if any(abs(pos[k] - outward['start'][k]) > 8 for k in carry_paths.AXES):
                    raise RuntimeError('not in carry pose before opening gripper')
                if self.gripper('open', dict(cmd), sample, lambda: self._live(sample)) is not True:
                    raise RuntimeError('gripper opening unconfirmed')
                self._last_motion = self.clock()
            self._route(cmd, 'to_grasp', sample, loaded=(op == 'place'))
            if not self.servo_only:
                self._evidence('target' if op == 'pick' else 'supported', cmd, sample)
            action = 'close' if op == 'pick' else 'open'
            if self.gripper(action, dict(cmd), sample, lambda: self._live(sample)) is not True:
                raise RuntimeError('gripper operation unconfirmed')
            self._last_motion = self.clock()
            if not self.servo_only:
                self._evidence('gripped' if op == 'pick' else 'released', cmd, sample)
            self._route(cmd, 'to_carry', sample, loaded=(op == 'pick'))
            if not self.servo_only:
                self._evidence('held' if op == 'pick' else 'released', cmd, sample)
            return True, None
        except Exception:
            self._unknown = True
            return False, 'arm_state_unknown'
        finally:
            self._lock.release()
