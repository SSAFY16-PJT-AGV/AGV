"""Best-effort shoulder/elbow hold. No hardware imports or movement API.

The caller must keep the same exclusive session throughout. Blocking I/O can
overrun a deadline and only the device can implement an independent stop.
"""
import math
import time

from .arm_trajectory import BOUNDS, TOL


_AXES = (2, 3)
_MAX_IO = .30
_CONFIRM_WINDOW = 1.25
_FIELDS = ('goal', 'position', 'torque', 'fault', 'pending', 'voltage',
           'temperature', 'moving', 'drive')


def _pair(data):
    return (isinstance(data, dict) and set(data) == {2, 3} and
            all(type(key) is int for key in data))


def _goals(values):
    if not _pair(values) or any(type(v) is not int or not 0 <= v <= 1023
                                for v in values.values()):
        raise ValueError('invalid owned pair')
    return dict(values)


def _validate(rows, expected, previous=None):
    if not _pair(rows):
        raise ValueError('incomplete pair')
    for i in _AXES:
        row = rows[i]
        low, high = BOUNDS[i]
        if not isinstance(row, dict) or any(type(row.get(k)) is not int for k in _FIELDS):
            raise ValueError('axis {} malformed feedback'.format(i))
        if (row['torque'] != 1 or row['fault'] or row['pending'] or
                not 55 < row['voltage'] < 90 or not 0 < row['temperature'] < 80 or
                not low - TOL <= row['position'] <= high + TOL or
                not 0 <= row['drive'] <= 2047 or
                row['moving'] not in (0, 1)):
            raise ValueError('axis {} invalid state'.format(i))
        if row['goal'] != expected[i] and (previous is None or row['goal'] != previous[i]):
            raise ValueError('axis {} unexpected goal'.format(i))


def hold_pair(io, owned, *, clock=time.monotonic, previous=None):
    """Request one paired hold, then confirm both axes from fresh scans.

    read_pair must acquire new 2/3 feedback on each call. previous may contain
    only goals verified immediately before the last group command, so a partial
    start can still be stopped. Do not retry on any result. 'held' describes
    readbacks, never an independently verified physical stop.
    """
    result = dict(status='cancelled', targets=None, attempted=False, samples=0,
                  error=None, physical_stop_verified=False)
    last = None

    def now():
        nonlocal last
        stamp = clock()
        if (type(stamp) not in (float, int) or not math.isfinite(stamp) or
                (last is not None and stamp < last)):
            raise ValueError('invalid hold clock')
        last = stamp
        return stamp

    def check(deadline):
        if now() >= deadline or io.exclusive() is not True:
            raise RuntimeError('pair deadline expired or ownership lost')
        at = now()
        if at >= deadline:
            raise RuntimeError('late ownership check')
        return at

    def read(expected, deadline, prior=None):
        check(deadline)
        rows = io.read_pair()
        _validate(rows, expected, prior)
        at = check(deadline)
        return rows, at

    try:
        deadline = now() + _MAX_IO
        expected = _goals(owned)
        prior = None if previous is None else _goals(previous)
        before, _ = read(expected, deadline, prior)
        targets = {i: before[i]['position'] for i in _AXES}
        sent = now()
        if sent >= deadline:
            raise RuntimeError('stale positions before paired write')
        result.update(status='unconfirmed', targets=targets, attempted=True)
        try:
            if io.hold_together(dict(targets)) is not True:
                result['error'] = 'unconfirmed transmission'
        except Exception as exc:
            result['error'] = 'uncertain transmission: {}'.format(exc)
        returned = now()
        if returned - sent >= _MAX_IO:
            raise RuntimeError('late paired write')

        end = returned + _CONFIRM_WINDOW
        stable_since = None
        count = 0
        # Also bound the number of observations if the clock stalls.
        for _ in range(128):
            rows, at = read(targets, min(end, now() + _MAX_IO))
            result['samples'] += 1
            pos = {i: rows[i]['position'] for i in _AXES}
            result['positions'] = pos
            if any(rows[i]['moving'] or abs(pos[i] - targets[i]) > 2 or
                   (rows[i]['drive'] & 1023) > 90 for i in _AXES):
                stable_since = None
                continue
            if stable_since is None:
                low, high = dict(pos), dict(pos)
                stable_since, count = at, 1
                continue
            for i in _AXES:
                low[i] = min(low[i], pos[i])
                high[i] = max(high[i], pos[i])
            if any(high[i] - low[i] > 1 for i in _AXES):
                stable_since = None
                continue
            count += 1
            if count >= 3 and at - stable_since >= .10:
                result['status'] = 'held'
                return result
        raise RuntimeError('unstable pair or stalled clock')
    except Exception as exc:
        error = result['error']
        result['error'] = '{} / {}'.format(error, exc) if error else str(exc)
        return result
