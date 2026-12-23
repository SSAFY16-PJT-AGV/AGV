"""Attended physical-1 N02 arm-only transition. No hardware opened on import.

Compute the remaining route from live feedback. No autonomous retry,
homing, jaw, camera tilt or torque change.
"""
import math
import time

from .servo_hold import hold_current_position
from .servo_snapshot import read_snapshot


# Physical-1 teaching and approach limits, not the servo's electrical range.
# This is a position envelope, not a collision model. Field clearance is required.
BOUNDS = {1: (360, 729), 2: (356, 568), 3: (406, 503), 4: (464, 468), 5: (523, 760)}
CLEARANCE = 568
TOL = 5
MAX_LEAD = 8
NORMAL_SPEED = 150
MAX_AGE = .30
RESISTANCE_SECONDS = .13
PROGRESS_SECONDS = .34
SETTLE_SECONDS = .10


def _check(valid, reason):
    if not valid:
        raise RuntimeError(reason)


def assess_start(samples):
    """Classify consecutive stationary scans. This cannot establish free travel.

    The offset signature is empirical for physical-1. A steady external load
    can produce exactly the same signature. Never use it to clear a stall.
    """
    _check(len(samples) >= 4, 'incomplete start window')
    previous = None
    for stamp, rows in samples:
        _check(type(stamp) in (float, int) and math.isfinite(stamp) and
               (previous is None or 0 < stamp - previous < MAX_AGE) and
               set(rows) == set(BOUNDS), 'stale or incomplete start window')
        previous = stamp
    _check(previous - samples[0][0] >= SETTLE_SECONDS, 'short start window')
    result = {}
    for i, (low, high) in BOUNDS.items():
        seq = [rows[i] for _, rows in samples]
        reason = 'unstable start axis {}'.format(i)
        tol = TOL if i <= 3 else 2
        for r in seq:
            _check(all(type(r.get(k)) is int for k in (
                'position', 'goal', 'speed', 'drive', 'torque', 'moving',
                'fault', 'pending', 'voltage', 'temperature')), reason)
            _check(r['torque'] == 1 and r['moving'] == r['fault'] == r['pending'] == 0
                   and 55 < r['voltage'] < 90 and 0 < r['temperature'] < 80
                   and 0 <= r['drive'] <= 2047 and 0 <= r['speed'] <= 1023
                   and low <= r['goal'] <= high and abs(r['position'] - r['goal']) <= tol
                   and r['goal'] == seq[0]['goal'] and r['speed'] == seq[0]['speed'], reason)
        positions = [r['position'] for r in seq]
        _check(max(positions) - min(positions) <= 2, reason)
        last = seq[-1]
        error = last['goal'] - last['position']
        drive = last['drive'] & 1023
        mode = 'steady'
        if any((r['drive'] & 1023) > (75 if i == 1 else 30) for r in seq):
            # Only the observed small, constant 2/3-tick corrections qualify.
            # Include direction and actual velocity, not just output magnitude.
            _check(i in (2, 3) and abs(error) in (2, 3)
                   and drive == 30 + 15 * (abs(error) - 1)
                   and bool(last['drive'] & 1024) == (error > 0)
                   and all(r['position'] == last['position'] and r['drive'] == last['drive']
                           and type(r.get('speed_now')) is int and r['speed_now'] == 0
                           for r in seq), reason)
            mode = 'holding_offset'
        result[i] = dict(mode=mode, error=error, drive=drive)
    return result


def _segments(rows, target):
    """Raise only if alignment is necessary and the arm is not already up."""
    align = [(i, target[i-1]) for i in (1, 3) if rows[i]['goal'] != target[i-1]]
    height = rows[2]['goal']
    if align and min(rows[2]['position'], height) < CLEARANCE - TOL:
        yield 2, CLEARANCE
        height = CLEARANCE
    for segment in align:
        yield segment
    if height != target[1]:
        yield 2, target[1]


def _next_goal(position, goal, direction, target, travelled):
    # Ease into and out of a segment. No catch-up for missed samples.
    remaining = direction * (target - position)
    edge = min(travelled, max(0, remaining - 6))
    lead = min(MAX_LEAD, 6 + max(0, edge) // 4)
    advance = min(MAX_LEAD, direction * (target - goal),
                  direction * (position - goal) + lead)
    return goal + direction * max(0, advance)


class _Monitor:
    """Feedback state for a single segment. Never reset progress on a write."""
    def __init__(self, start, dest, now):
        self.start = start
        self.direction = 1 if dest > start else -1
        self.dest = dest
        self.best = 0
        self.progress_at = now
        self.high_since = self.settled_at = None
        self.confirm_clear = False
        self.last_position = None

    def update(self, r, now):
        p, g = r['position'], r['goal']
        drive = r['drive'] & 1023
        done = g == self.dest
        gain = self.direction * (p - self.start)
        _check(gain >= self.best - 1 and self.direction * (p - g) <= 2,
               'reverse motion or overshoot')
        if gain >= self.best + 2:
            self.best, self.progress_at = gain, now
        # A single stationary high sample blocks ALL forward writes immediately.
        # Only repeated fresh measurements may distinguish recovery from a jam.
        if drive >= 110:
            if self.high_since is None:
                self.high_since = now
            _check(now - self.high_since < RESISTANCE_SECONDS, 'sustained resistance')
            self.confirm_clear = True
        else:
            self.high_since = None
        tracking = abs(p - g) <= 5 and drive <= 90
        stable = done and tracking and not r['moving']
        if stable and (self.last_position is None or abs(self.last_position - p) <= 1):
            if self.settled_at is None:
                self.settled_at = now
            if now - self.settled_at >= SETTLE_SECONDS:
                return 'settled'
        else:
            self.settled_at = None
        self.last_position = p
        if not stable:
            _check(now - self.progress_at < PROGRESS_SECONDS, 'no sustained progress')
        if done or not tracking:
            return 'wait'
        if self.confirm_clear:
            self.confirm_clear = False
            return 'wait'
        return 'advance'


def move_arm(bus, target, permitted, *, record, clock=time.monotonic,
             sleep=time.sleep, snapshot=read_snapshot):
    """Use an exclusive bus, a live field permit and the verified N02 record.

    A late or bypassed stop is still possible with blocking hardware. A failed
    attempt requires inspection; callers must not wrap this in a retry loop.
    """
    target = tuple(target)
    _check(len(target) == 3 and all(type(p) is int and BOUNDS[i][0] <= p <= BOUNDS[i][1]
                                   for i, p in enumerate(target, 1)),
           'unexpected N02 goal')
    sdk, exclusive = bus
    deadline = clock() + 60.
    goals = {}
    speeds = {}
    last_scan = None

    def permit():
        _check(permitted() is True and not sdk.recovery_required and clock() < deadline,
               'motion permit lost or timeout')

    def read(active=None):
        nonlocal last_scan
        permit()
        last_scan = clock()
        rows = snapshot(sdk, exclusive, clock, min(deadline, last_scan + MAX_AGE))
        _check(clock() - last_scan < MAX_AGE and set(rows) == set(range(1, 6)),
               'late or incomplete feedback')
        for i, r in rows.items():
            _check(r['torque'] == 1 and r['fault'] == r['pending'] == 0 and
                   55 < r['voltage'] < 90 and 0 < r['temperature'] < 80,
                   'axis {} fault, voltage, temperature or torque'.format(i))
            p, g = r['position'], r['goal']
            low, high = BOUNDS[i]
            tol = 2 if i > 3 else TOL
            _check(low <= g <= high and low - tol <= p <= high + tol,
                   'axis {} outside approach envelope'.format(i))
            load = r['drive'] & 1023
            _check(load < (160 if i == active else 110), 'axis {} load {}'.format(i, load))
            if goals:
                _check(g == goals[i] and r['speed'] == speeds[i], 'axis {} goal/speed changed'.format(i))
            if i != active:
                _check(not r['moving'] and load <= 90 and abs(p - g) <= tol,
                       'axis {} not holding'.format(i))
        if active in (1, 3):
            _check(rows[2]['position'] >= CLEARANCE - TOL, 'lost shoulder clearance')
        return rows

    def prepare_write(i, addr):
        _check(i in (1, 2, 3) and addr in (42, 46) and exclusive(), 'port lost')
        permit()
        _check(clock() - last_scan < MAX_AGE, 'stale command')
        return min(deadline, clock() + MAX_AGE)

    initial = read()
    samples = [(clock(), initial)]
    for i, row in initial.items():
        goals[i], speeds[i] = row['goal'], row['speed']
    for _ in range(3):
        sleep(.03)
        rows = read()
        samples.append((clock(), rows))
    start_state = assess_start(samples)
    record(dict(action='start', axes=start_state))
    # This legacy entry only runs the sequential 150 profile. A hold under
    # load is not an approval to take that route or to clear prior stalls.
    segments = tuple(_segments(rows, target))
    if segments:
        _check(not any(a['mode'] == 'holding_offset' for a in start_state.values()),
               'holding offset outside sequential motion profile')
    for axis, dest in segments:
        rows = read()
        if axis in (1, 3):
            _check(rows[2]['position'] >= CLEARANCE - TOL, 'insufficient clearance')
        if speeds[axis] != NORMAL_SPEED:
            sdk.write_word(axis, 46, NORMAL_SPEED, clock, prepare_write(axis, 46))
            speeds[axis] = NORMAL_SPEED
            rows = read()
        start = rows[axis]['position']
        sign = 1 if dest > goals[axis] else -1
        _check(sign * (dest - start) >= 0 and abs(start - goals[axis]) <= TOL,
               'unexpected direction or offset')
        monitor = _Monitor(start, dest, clock())
        last_command_position = None
        owned = None
        try:
            while True:
                r = rows[axis]
                p, g, drive = r['position'], r['goal'], r['drive'] & 1023
                now = clock()
                event = dict(axis=axis, time=now, position=p, goal=g, drive=drive,
                             moving=r['moving'])
                record(dict(event, action='sample'))
                state = monitor.update(r, now)
                if state == 'settled':
                    record(dict(event, action='settled'))
                    break
                if state == 'advance' and (last_command_position is None or
                                           sign * (p - last_command_position) >= 2):
                    new = _next_goal(p, g, sign, dest, sign * (p - start))
                    _check(0 < sign * (new - g) <= MAX_LEAD and
                           0 <= sign * (new - p) <= MAX_LEAD and
                           sign * (dest - new) >= 0, 'waypoint outside envelope')
                    end = prepare_write(axis, 42)
                    owned = new
                    sdk.write_word(axis, 42, new, clock, end)
                    goals[axis] = new
                    last_command_position = p
                    record(dict(event, action='command', goal=new))
                sleep(max(0., .04 - (clock() - last_scan)))
                rows = read(axis)
        except BaseException:
            # Never repeat an uncertain write. Hold only our own last goal.
            if owned is not None and not sdk.recovery_required and exclusive():
                result = hold_current_position(
                    sdk, axis, owned, clock=clock,
                    authorize=lambda row: (exclusive() and not sdk.recovery_required and
                                            55 < row['voltage'] < 90 and
                                            row['speed'] == NORMAL_SPEED and
                                            abs(row['position'] - owned) <= MAX_LEAD + 2))
                record(dict(axis=axis, action='hold', result=result))
            raise
    _check(tuple(goals[i] for i in (1, 2, 3)) == target, 'incomplete trajectory')
    for _ in range(3):
        rows = read()
        sleep(.04)
    permit()
    return rows
