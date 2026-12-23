"""Read-only N02 timing estimates. No bus, packet generation or motion."""
import math

from .arm_trajectory import BOUNDS, NORMAL_SPEED, TOL


def _seconds(value):
    if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
        raise ValueError('expected nonnegative finite seconds')
    return value


def plan(rows, taught, seconds=5.):
    """Compare all five axes. Keep the live jaw and tilt goals unchanged.

    Rates are signed ideal ticks/s. speed is the positive integer magnitude
    for an ideal model, or None for an axis which should keep holding.
    """
    if not _seconds(seconds) or len(taught) != 5 or set(rows) != set(BOUNDS):
        raise ValueError('expected a five-axis reading and positive duration')
    result = []
    for axis, target in enumerate(taught, 1):
        row = rows[axis]
        p, old = row.get('position'), row.get('goal')
        lo, hi = BOUNDS[axis]
        tol = TOL if axis <= 3 else 2
        if (not all(type(x) is int for x in (target, p, old)) or
                not lo <= target <= hi or not lo <= old <= hi or
                not lo-tol <= p <= hi+tol or abs(old-p) > tol or
                row.get('moving') != 0 or row.get('fault') != 0 or row.get('torque') != 1):
            raise ValueError('axis {} outside stationary profile'.format(axis))
        goal = target if axis <= 3 else old
        delta = target - p
        rate = delta / seconds
        speed, eta = None, None
        if goal != old and goal != p:
            if abs(rate) > NORMAL_SPEED:
                raise ValueError('requested duration too short for axis {}'.format(axis))
            speed = max(1, int(abs(rate) + .5))
            eta = abs(delta) / speed
        result.append(dict(axis=axis, position=p, taught=target, delta=delta,
                           goal=goal, rate=rate, speed=speed, eta=eta))
    return tuple(result)


def predict(profile, elapsed):
    """Ideal constant speeds, no acceleration, friction or feedback lag."""
    _seconds(elapsed)
    positions = []
    for r in profile:
        p, g = r['position'], r['goal']
        if r['speed'] is not None:
            distance = min(abs(g-p), elapsed * r['speed'])
            p += distance if g > p else -distance
        positions.append(p)
    return tuple(positions)
