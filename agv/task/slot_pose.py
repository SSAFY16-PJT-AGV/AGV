"""Map-bound, reversible preparation on a single SC bus. No I/O on import."""
from contextlib import contextmanager
import json
from threading import Lock
from time import monotonic, sleep

from ..tools import teach_shelf
from .servo_init_controller import (MAX_SNAPSHOT_SECONDS, MAX_WRITE_SECONDS, ServoCodecError,
                                    ServoCommunicationError, plan_motion)


AXES = '12345'
POSITION_TOLERANCE_TICKS = 2
# Get shoulder clearance before turning. Axis 4 is always read-only.
OUTBOUND = '2135'


def _require(ok):
    if not ok:
        raise ValueError('invalid measured slot pose profile')


def _unique(pairs):
    data = dict(pairs)
    _require(len(data) == len(pairs))
    return data


def _matches_layout(saved, current):
    """Allow 180 or 180.0 for a dimension, never True for an ID or angle."""
    if isinstance(current, dict):
        return (isinstance(saved, dict) and saved.keys() == current.keys() and
                all(_matches_layout(saved[k], value) for k, value in current.items()))
    if isinstance(current, list):
        return (isinstance(saved, list) and len(saved) == len(current) and
                all(_matches_layout(a, b) for a, b in zip(saved, current)))
    if type(current) is float:  # SlotMap normalizes dimensions and angles to floats.
        return type(saved) in (int, float) and saved == current
    return type(saved) is type(current) and saved == current


def load_profile(path, robot_id, slots):
    """Accept only locally measured round trips matching this robot and map revision."""
    try:
        with open(path, encoding='utf8') as source:
            p = json.load(source, object_pairs_hook=_unique)
    except (OSError, TypeError) as exc:
        raise ValueError('cannot read slot pose profile') from exc
    _require(isinstance(p, dict) and isinstance(p.get('ready'), dict) and p['ready'])
    fields = {'robot', 'map_id', 'measured', 'round_trip_verified', 'bounds', 'speeds',
              'start', 'step_ticks', 'ready'}
    arcs = {s: slots.binding(s) for s in p['ready'] if slots.arc(s) is not None}
    if arcs:
        fields.update(('layout', 'pan_increases_toward'))
        if not _matches_layout(p.get('layout'), arcs):
            raise ValueError('missing or stale measured arc shelf layout')
        if p.get('pan_increases_toward') not in ('left', 'right'):
            raise ValueError('calibrated pan direction must be left or right')
    _require(set(p) == fields)
    _require(isinstance(robot_id, str) and robot_id and p['robot'] == robot_id and
             isinstance(p['map_id'], str) and p['map_id'] and p['map_id'] == slots.map_ref and
             p['measured'] is True and p['round_trip_verified'] is True and
             type(p['step_ticks']) is int and 1 <= p['step_ticks'] <= 10)
    for name in ('bounds', 'speeds', 'start'):
        _require(isinstance(p[name], dict) and set(p[name]) == set(AXES))
    for k, limits in p['bounds'].items():
        speed, start = p['speeds'][k], p['start'][k]
        _require(type(speed) is int and 1 <= speed <= 1023)
        _require(isinstance(limits, list) and len(limits) == 2 and
                 all(type(x) is int for x in limits + [start]) and
                 0 <= limits[0] < limits[1] <= 1023 and limits[0] <= start <= limits[1])
    for shelf, taught in p['ready'].items():
        _require(isinstance(taught, dict) and taught)
        for key, pose in taught.items():
            slot = int(key)
            _require(key == str(slot) and slot > 0)
            slots.destination(shelf, slot)
            _require(isinstance(pose, dict) and set(pose) == set(OUTBOUND))
            for k, goal in pose.items():
                lo, hi = p['bounds'][k]
                _require(type(goal) is int and lo <= goal <= hi)
            _require(pose['2'] >= p['start']['2'])
        if shelf in arcs:
            # Slots run left to right. Even a partial teaching must have disjoint
            # feedback bands in calibrated pan order. Never interpolate a goal.
            direction = 1 if p['pan_increases_toward'] == 'right' else -1
            pans = [taught[key]['1'] for key in sorted(taught, key=int)]
            for a, b in zip(pans, pans[1:]):
                if direction * (b - a) <= 2 * POSITION_TOLERANCE_TICKS:
                    raise ValueError('reversed or overlapping pan targets for ' + shelf)
    return _SlotPoses(p)


def _check_bus(bus):
    sdk, exclusive = bus
    if sdk.recovery_required or not exclusive():
        raise RuntimeError('servo port unavailable or no longer exclusive')


def _snapshot(bus, clock, deadline):
    """The adapter invokes clock before and after each register transaction."""
    sdk, _ = bus
    _check_bus(bus)
    until = min(deadline, clock() + MAX_SNAPSHOT_SECONDS)
    try:
        rows = {k: sdk.read_axis(int(k), clock, until) for k in AXES}
    except ServoCommunicationError as exc:
        raise RuntimeError(str(exc)) from exc
    _check_bus(bus)
    if clock() >= until:
        raise RuntimeError('servo response timeout')
    for k, row in rows.items():
        for name, value in row.items():
            limit = 255 if name in ('moving', 'torque', 'fault', 'voltage') else 65535
            if type(value) is not int or not 0 <= value <= limit:
                raise RuntimeError('malformed %s on axis %s' % (name, k))
    return rows


def _check_axis(k, row, goal, speed, limits, active=False):
    lo, hi = limits
    if not lo <= row['position'] <= hi or not lo <= goal <= hi:
        raise RuntimeError('out of range on axis ' + k)
    for field, expected in [('torque', 1), ('fault', 0), ('speed', speed), ('goal', goal)]:
        if row[field] != expected:
            raise RuntimeError('%s mismatch on axis %s (%d, expected %d)' %
                               (field, k, row[field], expected))
    if not 1 <= speed <= 1023 or row['voltage'] <= 55 or (row['drive'] & 1023) >= 300:
        raise RuntimeError('invalid speed, voltage or load on axis ' + k)
    if active and row['moving'] == 1:
        return False
    if row['moving'] or abs(row['position'] - goal) > POSITION_TOLERANCE_TICKS:
        raise RuntimeError('unconfirmed servo position on axis ' + k)
    return True


def _confirm(bus, profile, expected, clock, deadline, active=None):
    until = min(deadline, clock() + 1.)
    while True:
        rows = _snapshot(bus, clock, until)
        settled = True
        for k, goal in expected.items():
            if not _check_axis(k, rows[k], goal, profile['speeds'][k],
                               profile['bounds'][k], k == active):
                settled = False
        if settled:
            return
        sleep(.04)


def read_axes():
    """One raw diagnostic snapshot, including faults. Never authorizes a movement."""
    with teach_shelf.read_bus() as bus:
        rows = _snapshot(bus, monotonic, monotonic() + 1.)
        for row in rows.values():
            row['load'] = row.pop('drive')
        return rows


def capture_start():
    """An energized driving pose must match a stable set of target registers."""
    with teach_shelf.read_bus() as bus:
        samples = []
        for i in range(3):
            if i:
                sleep(.08)
            rows = _snapshot(bus, monotonic, monotonic() + 1.)
            samples.append(rows)
            for k, row in rows.items():
                initial = samples[0][k]
                _check_axis(k, row, initial['goal'], initial['speed'], (0, 1023))
        for k in AXES:
            values = [s[k]['position'] for s in samples]
            if max(values) - min(values) > teach_shelf.MAX_SPAN:
                raise RuntimeError('unstable position on axis ' + k)
        return dict(start={k: row['goal'] for k, row in rows.items()},
                    speeds={k: row['speed'] for k, row in rows.items()})


def capture_ready():
    """A manually taught position may differ from an unpowered axis's stale goal."""
    with teach_shelf.read_bus() as bus:
        ticks = teach_shelf.capture(*bus)['ticks']
        return {k: ticks[k] for k in OUTBOUND}


def _path(profile, target):
    """Remember both ends of each step so a short last step is reversed first."""
    current = tuple(profile['start'][k] for k in AXES)
    for k in OUTBOUND:
        axis = int(k)
        low, high = profile['bounds'][k]
        for point in plan_motion(current, axis, target[k], low, high, profile['step_ticks']):
            yield k, current[axis - 1], point[axis - 1]
            current = point


class _SlotPoses:
    def __init__(self, profile):
        self._profile = profile
        self._bus = None
        self._failed = False
        self._lock = Lock()

    def supports(self, shelf, slot):
        return (not self._failed and isinstance(shelf, str) and type(slot) is int and
                str(slot) in self._profile['ready'].get(shelf, {}))

    def matches_layout(self, slots, shelf):
        """Recheck the requested shelf against the plan in force for this order."""
        if (slots.map_ref != self._profile['map_id'] or not isinstance(shelf, str)
                or shelf not in self._profile['ready']):
            return False
        saved = self._profile.get('layout', {}).get(shelf)
        current = slots.binding(shelf) if slots.arc(shelf) is not None else None
        return _matches_layout(saved, current)

    @contextmanager
    def connect(self):
        """Preflight before camera, drive or MQTT. Hold ownership for the whole session."""
        if self._failed or self._bus is not None:
            raise RuntimeError('servo session unavailable')
        with teach_shelf.read_bus() as bus:
            sdk, _ = bus
            if not callable(getattr(sdk.packet, 'writeTxRx', None)):
                raise RuntimeError('servo SDK lacks writeTxRx')
            _confirm(bus, self._profile, self._profile['start'], monotonic, monotonic() + 1.)
            self._bus = bus
            try:
                yield self
            finally:
                # The receiver cancels its worker first. Never close a port mid-transaction.
                with self._lock:
                    self._bus = None

    def check_start(self):
        """A long idle period can invalidate the last verified driving pose."""
        with self._lock:
            if self._bus is None or self._failed:
                return False
            try:
                _confirm(self._bus, self._profile, self._profile['start'], monotonic, monotonic() + 1.)
            except Exception:
                self._failed = True
                raise
            return True

    def move(self, shelf, slot, permitted, on_ready):
        if not self._lock.acquire(False):
            raise RuntimeError('servo cycle in progress')
        try:
            if self._bus is None or self._failed:
                raise RuntimeError('servo session unavailable')
            if not self.supports(shelf, slot):
                raise ValueError('untaught slot')
            try:
                self._cycle(self._profile['ready'][shelf][str(slot)], permitted, on_ready)
            except BaseException:
                # Any interrupted or ambiguous operation requires external recovery.
                self._failed = True
                raise
            return True
        finally:
            self._lock.release()

    def _cycle(self, target, permitted, on_ready):
        if not callable(permitted) or not callable(on_ready):
            raise ValueError('live permission and ready callback required')
        deadline = monotonic() + 60.
        profile, bus = self._profile, self._bus
        sdk, _ = bus
        expected = dict(profile['start'])

        def clock():
            if permitted() is not True:
                raise RuntimeError('slot pose interrupted')
            now = monotonic()
            if now >= deadline:
                raise RuntimeError('slot pose timeout')
            return now

        def advance(k, goal):
            _check_bus(bus)
            until = min(deadline, clock() + MAX_WRITE_SECONDS)
            try:
                sdk.write_word(int(k), 42, goal, clock, until)
            except (ServoCommunicationError, ServoCodecError) as exc:
                raise RuntimeError(str(exc)) from exc
            expected[k] = goal
            sleep(.04)
            _confirm(bus, profile, expected, clock, deadline, k)

        path = list(_path(profile, target))
        _confirm(bus, profile, expected, clock, deadline)
        for k, _, goal in path:
            advance(k, goal)
        _confirm(bus, profile, expected, clock, deadline)
        on_ready()
        _confirm(bus, profile, expected, clock, deadline)
        for k, previous, _ in reversed(path):
            advance(k, previous)
        _confirm(bus, profile, profile['start'], clock, deadline)
