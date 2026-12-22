# -*- coding: utf-8 -*-
"""Guarded single-axis servo steps, plus dry-run planning and trace analysis.

Importing or running this module performs no I/O and opens no ports. The SDK
adapter requires an already-open packet handler and port, supplied by a caller.
Calling execute_one_step with those objects can move a real robot. It is NOT a
collision detector or an emergency stop. Caller-supplied safety attestations and
limits must come from independent physical verification for the current pose.

The robot may fall or drift if torque is removed; this module never determines
whether holding or releasing torque is safe. Read failure means state unknown.
"""
from __future__ import division

import math
import time


def _integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _check_parameters(axis, target, low, high):
    if not all(_integer(value) for value in (axis, target, low, high)):
        raise ValueError('axis, target and limits must be integers')
    if axis not in range(1, 6) or not 0 <= low <= target <= high <= 1023:
        raise ValueError('invalid axis, target or limits')


def _positions(values):
    if not isinstance(values, (tuple, list)) or len(values) != 5:
        raise ValueError('five positions required')
    if any(not _integer(value) or not 0 <= value <= 1023 for value in values):
        raise ValueError('invalid position')
    return tuple(values)


def plan_motion(current, axis, target, low, high, max_step):
    """Return hypothetical five-axis waypoints; never communicate with hardware.

    The caller supplies the assumed interval and step. This does not establish
    that either the interval or any intermediate waypoint is mechanically safe.
    """
    _check_parameters(axis, target, low, high)
    position = list(_positions(current))
    if not _integer(max_step) or not 1 <= max_step <= 10:
        raise ValueError('max_step must be an integer between 1 and 10')
    index = axis - 1
    if not low <= position[index] <= high:
        raise ValueError('initial position outside assumed interval')
    points = []
    while position[index] != target:
        remaining = target - position[index]
        position[index] += (1 if remaining > 0 else -1) * min(abs(remaining), max_step)
        points.append(tuple(position))
    return tuple(points)


def analyze_trace(samples, axis, target, low, high, tolerance, stall_seconds,
                  max_drive, min_voltage):
    """Analyze a single already-recorded or synthetic move, without device I/O.

    Each sample is (monotonic_seconds, five_positions, readback_goal, fault,
    drive_magnitude, voltage_raw). Values are raw and their meaning depends on
    the verified servo model. A tolerance result means only position proximity;
    it does not mean the axis has settled or the motion was safe.
    """
    _check_parameters(axis, target, low, high)
    if (not _integer(tolerance) or tolerance < 0 or
            not _finite(stall_seconds) or stall_seconds <= 0 or
            not _finite(max_drive) or max_drive <= 0 or
            not _finite(min_voltage) or min_voltage < 0):
        raise ValueError('invalid monitoring thresholds')
    index = axis - 1
    baseline = None
    last_time = None
    last_progress = None
    best_error = None
    position = None

    def result(status, observed):
        return {'status': status, 'position': observed,
                'error': None if observed is None else abs(target - observed),
                'hardware_control': False}

    for sample in samples:
        if sample is None:
            return result('read_failure', None)
        try:
            timestamp, values, goal, fault, drive, voltage = sample
            values = _positions(values)
            if not all(_finite(value) for value in (timestamp, goal, fault, drive, voltage)):
                raise ValueError('invalid telemetry')
        except (TypeError, ValueError):
            return result('read_failure', None)
        position = values[index]
        if last_time is not None and timestamp <= last_time:
            return result('invalid_time', None)
        last_time = timestamp
        if baseline is None:
            baseline = values
            last_progress = timestamp
            best_error = abs(target - position)
        if fault != 0:
            return result('fault', position)
        if drive < 0 or drive >= max_drive or voltage <= min_voltage:
            return result('electrical_limit', position)
        if not low <= position <= high:
            return result('outside_bounds', position)
        if any(abs(values[i] - baseline[i]) > 2 for i in range(5) if i != index):
            return result('other_axis_moved', position)
        if goal != target:
            return result('goal_mismatch', position)
        error = abs(target - position)
        if error <= tolerance:
            return result('within_tolerance', position)
        if error < best_error:
            best_error = error
            last_progress = timestamp
        elif timestamp - last_progress >= stall_seconds:
            return result('stalled', position)
    return result('incomplete', position)


class ServoCommunicationError(Exception):
    """A read or write failed; the physical effect may be unknown."""


class ServoCodecError(Exception):
    """The SDK's two-byte packet encoding cannot be verified."""


class ServoTelemetryStale(ServoCommunicationError):
    """A completed I/O operation exceeded its observation deadline."""


# These software limits are conservative freshness checks, not hardware stop
# guarantees. Synchronous SDK calls cannot be interrupted by these checks.
MAX_SNAPSHOT_SECONDS = 0.5
MAX_WRITE_SECONDS = 0.5
MAX_STOP_SNAPSHOT_SECONDS = 0.1


def _check_deadline(clock, deadline):
    if deadline is not None:
        now = clock()
        if not _finite(now) or now >= deadline:
            raise ServoTelemetryStale('I/O observation deadline expired')


REQUIRED_SAFETY = ('range_measured', 'path_checked', 'supported',
                   'operator_present', 'exclusive_bus', 'register_map_verified',
                   'stop_method_verified', 'prior_stall_resolved')


class SDKAdapter(object):
    """Wrap an existing Waveshare SC packet handler and already-open port.

    Assumes SC register addresses and big-endian SDK configuration have been
    independently verified. Never opens a port or changes torque. Read and
    write status and servo packet error are checked on every operation.
    """
    def __init__(self, packet, port):
        self.packet = packet
        self.port = port
        # A latched adapter is deliberately not reusable after an ambiguous
        # motion. Recreating this in-memory object is not a safety reset.
        self.recovery_required = False

    def verify_codec(self):
        """Probe the packet class with detached fake I/O; never touch self.port.

        Checks SDK encoding and decoding, not the servo's actual register map,
        firmware or the full transmitted packet. It cannot prevent concurrent
        mutation of SDK globals; exclusive ownership is still required.
        """
        encoded = []
        try:
            cls = type(self.packet)
            for name in ('read2ByteTxRx', 'write2ByteTxRx'):
                method = getattr(self.packet, name)
                if getattr(method, '__func__', None) is not getattr(cls, name, None):
                    raise ServoCodecError('instance codec method differs from class')
            probe = object.__new__(cls)
            probe.writeTxRx = lambda port, axis, address, length, data: (
                encoded.append((axis, address, length, list(data))) or (0, 0))
            probe.readTxRx = lambda port, axis, address, length: ([3, 104], 0, 0)
            # A throwaway object, never the real port, is passed to both calls.
            fake_port = object()
            write_result = probe.write2ByteTxRx(fake_port, 5, 42, 872)
            decoded, code, error = probe.read2ByteTxRx(fake_port, 5, 56)
            ok = (write_result == (0, 0) and code == 0 and error == 0 and
                  encoded == [(5, 42, 2, [3, 104])] and decoded == 872)
            return {'ok': ok, 'encoded_872': encoded[0][3] if encoded else None,
                    'decoded_872': decoded}
        except Exception as error:
            return {'ok': False, 'encoded_872': None, 'decoded_872': None,
                    'error': str(error)}

    def _read(self, axis, address, width, clock=None, deadline=None):
        clock = clock or time.monotonic
        _check_deadline(clock, deadline)
        fn = self.packet.read1ByteTxRx if width == 1 else self.packet.read2ByteTxRx
        value, code, error = fn(self.port, axis, address)
        _check_deadline(clock, deadline)
        if code != 0 or error != 0:
            raise ServoCommunicationError('read axis {} address {} failed: {} {}'.format(
                axis, address, code, error))
        return value

    def read_axis(self, axis, clock=None, deadline=None):
        fields = (('position', 56, 2), ('goal', 42, 2), ('speed', 46, 2),
                  ('torque', 40, 1), ('fault', 65, 1), ('moving', 66, 1),
                  ('drive', 60, 2), ('voltage', 62, 1))
        return dict((name, self._read(axis, address, width, clock, deadline))
                    for name, address, width in fields)

    def write_word(self, axis, address, value, clock=None, deadline=None):
        clock = clock or time.monotonic
        _check_deadline(clock, deadline)
        if address not in (42, 46):
            raise ValueError('only position and speed writes are supported')
        if not self.verify_codec()['ok']:
            raise ServoCodecError('SC big-endian SDK codec check failed')
        _check_deadline(clock, deadline)
        code, error = self.packet.write2ByteTxRx(self.port, axis, address, value)
        _check_deadline(clock, deadline)
        if code != 0 or error != 0:
            raise ServoCommunicationError('write axis {} address {} failed: {} {}'.format(
                axis, address, code, error))


def execute_one_step(adapter, axis, target, bounds, safety, speed, max_drive,
                     min_voltage, stall_seconds, clock=None, sleep=None,
                     outer_deadline=None):
    """Execute one requested <=10-tick step after explicit independent checks.

    Returns telemetry and a status. Torque is never switched; starting requires
    the active axis already holding its exact present position. The named
    safety attestations are claims by the caller, not verified by software.
    On failure after a goal write, a fresh valid read may be used to request a
    hold at current position; communication failure means even stopping is
    unconfirmed. Torque remains as it was; physical state remains unknown.
    No repeat, axis sequencing, or automatic home is provided.
    """
    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    events = []

    def bounded_deadline(interval):
        deadline = clock() + interval
        return min(deadline, outer_deadline) if outer_deadline is not None else deadline

    def outcome(status, detail='', hold=None):
        return {'status': status, 'detail': detail, 'hold': hold,
                'physical_state': 'unknown', 'events': events,
                'torque_policy': 'unchanged; no automatic release'}

    if adapter.recovery_required:
        return outcome('recovery_required', 'previous motion outcome requires independent recovery')
    if not isinstance(safety, dict) or any(safety.get(k) is not True for k in REQUIRED_SAFETY):
        return outcome('precondition_failed', 'independent safety evidence missing')
    try:
        low, high = bounds
        _check_parameters(axis, target, low, high)
        if (not _integer(speed) or not 1 <= speed <= 100 or
                not _finite(max_drive) or max_drive <= 0 or
                not _finite(min_voltage) or min_voltage < 0 or
                not _finite(stall_seconds) or stall_seconds <= 0):
            raise ValueError('invalid motion or monitoring parameters')
    except (ValueError, TypeError):
        return outcome('precondition_failed', 'invalid limits or parameters')

    def validate(row):
        return (all(_integer(row[key]) for key in
                    ('position', 'goal', 'speed', 'torque', 'fault', 'moving', 'drive', 'voltage'))
                and 0 <= row['position'] <= 1023 and 0 <= row['goal'] <= 1023)

    try:
        if not adapter.verify_codec()['ok']:
            return outcome('codec_unverified', 'SC big-endian SDK codec check failed')
        deadline = bounded_deadline(MAX_SNAPSHOT_SECONDS)
        baseline = [adapter.read_axis(i, clock, deadline) for i in range(1, 6)]
        events.append(('before', baseline))
        if any(not validate(row) or row['fault'] != 0 or row['moving'] != 0 for row in baseline):
            return outcome('precondition_failed', 'invalid feedback, fault or movement')
        active = baseline[axis - 1]
        start = active['position']
        if (active['torque'] != 1 or active['goal'] != start or
                not low <= start <= high or abs(target - start) > 10 or target == start or
                (active['drive'] & 1023) >= max_drive or active['voltage'] <= min_voltage):
            return outcome('precondition_failed', 'axis state, limits or step not verified')
    except KeyboardInterrupt:
        adapter.recovery_required = True
        return outcome('interrupted', 'interrupted before goal write; device state unknown')
    except ServoTelemetryStale as error:
        adapter.recovery_required = True
        return outcome('telemetry_stale', str(error))
    except Exception as error:
        adapter.recovery_required = True
        return outcome('communication_failed', str(error))

    goal_written = False

    def stop(status, detail):
        # Even a confirmed goal write is not evidence of physical stopping.
        if goal_written or status in ('interrupted', 'communication_failed',
                                      'telemetry_stale', 'codec_unverified', 'read_failure'):
            adapter.recovery_required = True
        hold = 'not attempted; no goal write'
        if goal_written:
            hold = 'unconfirmed'
            if status not in ('communication_failed', 'telemetry_stale', 'read_failure', 'timeout'):
                try:
                    deadline = bounded_deadline(MAX_STOP_SNAPSHOT_SECONDS)
                    fresh = adapter.read_axis(axis, clock, deadline)
                    events.append(('stop_read', fresh))
                    if (validate(fresh) and fresh['torque'] == 1 and fresh['fault'] == 0
                            and low <= fresh['position'] <= high):
                        adapter.write_word(axis, 42, fresh['position'], clock, deadline)
                        check = adapter.read_axis(axis, clock, deadline)
                        events.append(('hold_read', check))
                        if validate(check) and check['goal'] == fresh['position'] and check['torque'] == 1:
                            hold = 'goal read back; mechanical stop not confirmed'
                except KeyboardInterrupt:
                    events.append(('stop_error', 'interrupted during best-effort hold'))
                except Exception as error:
                    events.append(('stop_error', str(error)))
        return outcome(status, detail, hold)

    try:
        adapter.write_word(axis, 46, speed, clock, bounded_deadline(MAX_WRITE_SECONDS))
        # A failed goal write can still have reached the servo; mark before I/O.
        goal_written = True
        started = clock()
        adapter.write_word(axis, 42, target, clock, bounded_deadline(MAX_WRITE_SECONDS))
        last_progress = started
        best_error = abs(target - start)
        while True:
            deadline = min(started + 3.0, bounded_deadline(MAX_SNAPSHOT_SECONDS))
            rows = [adapter.read_axis(i, clock, deadline) for i in range(1, 6)]
            now = clock()
            events.append(('sample', now, rows))
            if now - started >= 3.0:
                return stop('timeout', 'step exceeded time limit')
            if now - last_progress >= stall_seconds:
                return stop('stalled', 'progress observation deadline exceeded')
            if any(not validate(row) for row in rows):
                return stop('read_failure', 'invalid telemetry')
            row = rows[axis - 1]
            if any(row_['fault'] != 0 for row_ in rows):
                return stop('fault', 'servo reports fault')
            if any(rows[i]['torque'] != baseline[i]['torque']
                   for i in range(5) if i != axis - 1):
                return stop('other_axis_torque_changed', 'other axis torque state changed')
            if any(abs(rows[i]['position'] - baseline[i]['position']) > 2
                   or rows[i]['moving'] != 0 for i in range(5) if i != axis - 1):
                return stop('other_axis_moved', 'other axis drifted or is moving')
            if (row['torque'] != 1 or row['goal'] != target or row['speed'] != speed or
                    not low <= row['position'] <= high):
                return stop('feedback_mismatch', 'goal, speed, torque or position mismatch')
            if (row['drive'] & 1023) >= max_drive or row['voltage'] <= min_voltage:
                return stop('electrical_limit', 'drive or voltage limit')
            error = abs(target - row['position'])
            if error == 0 and row['moving'] == 0:
                return outcome('reached', 'target read back; physical safety unverified')
            if error < best_error:
                best_error = error
                last_progress = now
            sleep(0.05)
    except KeyboardInterrupt:
        return stop('interrupted', 'interrupted; physical state and stopping unknown')
    except ServoTelemetryStale as error:
        return stop('telemetry_stale', str(error))
    except ServoCodecError as error:
        return stop('codec_unverified', str(error))
    except Exception as error:
        return stop('communication_failed', str(error))


def initialize_sequence(adapter, steps, expected_final, clock=None, sleep=None,
                        max_sequence_seconds=30.0):
    """Execute only caller-supplied, independently verified single-axis steps.

    No steps, axes, bounds, safety attestations, speeds or home values are
    inferred. Calling this function can move a real robot; importing the module
    cannot. Each step must supply all arguments used by execute_one_step except
    the adapter and clock. Any failure prevents subsequent steps. The returned
    verification covers readback only and does not prove mechanical safety.
    """
    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    results = []

    def outcome(status, detail='', **extra):
        if status in ('interrupted', 'communication_failed', 'telemetry_stale') or (
                results and status != 'verified'):
            adapter.recovery_required = True
        result = {'status': status, 'detail': detail, 'steps': results,
                  'physical_state': 'unknown',
                  'torque_policy': 'unchanged; no automatic release'}
        result.update(extra)
        return result

    if adapter.recovery_required:
        return outcome('recovery_required', 'previous motion outcome requires independent recovery')
    names = ('axis', 'target', 'bounds', 'safety', 'speed', 'max_drive',
             'min_voltage', 'stall_seconds')
    plan = []
    final_steps = {}
    try:
        if (not _finite(max_sequence_seconds) or max_sequence_seconds <= 0 or
                not isinstance(steps, (list, tuple)) or not steps or not isinstance(expected_final, dict)):
            raise ValueError('explicit steps and expected final positions required')
        expected = dict(expected_final)
        if not expected:
            raise ValueError('expected final positions required')
        for item in steps:
            if not isinstance(item, dict) or any(name not in item for name in names):
                raise ValueError('a step is missing parameters')
            spec = dict((name, item[name]) for name in names)
            spec['bounds'] = tuple(spec['bounds'])
            spec['safety'] = dict(spec['safety'])
            low, high = spec['bounds']
            _check_parameters(spec['axis'], spec['target'], low, high)
            if any(spec['safety'].get(key) is not True for key in REQUIRED_SAFETY):
                raise ValueError('step safety evidence missing')
            if (not _integer(spec['speed']) or not 1 <= spec['speed'] <= 100 or
                    not _finite(spec['max_drive']) or spec['max_drive'] <= 0 or
                    not _finite(spec['min_voltage']) or spec['min_voltage'] < 0 or
                    not _finite(spec['stall_seconds']) or spec['stall_seconds'] <= 0):
                raise ValueError('invalid step thresholds')
            plan.append(spec)
            final_steps[spec['axis']] = spec['target']
        if (expected != final_steps or
                any(not _integer(axis) or not _integer(value) for axis, value in expected.items())):
            raise ValueError('expected final positions must match each last supplied step')
    except (TypeError, ValueError, KeyError):
        return outcome('precondition_failed', 'invalid or incomplete explicit sequence')

    try:
        sequence_deadline = clock() + max_sequence_seconds
    except KeyboardInterrupt:
        return outcome('interrupted', 'interrupted before sequence; physical state unknown')

    def read_all():
        deadline = min(sequence_deadline, clock() + MAX_SNAPSHOT_SECONDS)
        return [adapter.read_axis(axis, clock, deadline) for axis in range(1, 6)]

    try:
        if not adapter.verify_codec()['ok']:
            return outcome('codec_unverified', 'SDK byte order not verified')
        initial = read_all()
        virtual = [row['position'] for row in initial]
        if any(row['fault'] != 0 or row['moving'] != 0 for row in initial):
            return outcome('precondition_failed', 'initial fault or movement')
        for spec in plan:
            index = spec['axis'] - 1
            low, high = spec['bounds']
            delta = abs(spec['target'] - virtual[index])
            if not low <= virtual[index] <= high or not 1 <= delta <= 10:
                return outcome('precondition_failed', 'step start, interval or size invalid')
            virtual[index] = spec['target']
    except KeyboardInterrupt:
        return outcome('interrupted', 'interrupted during initial check; physical state unknown')
    except ServoTelemetryStale as error:
        return outcome('telemetry_stale', str(error))
    except Exception as error:
        return outcome('communication_failed', str(error))

    expected_positions = [row['position'] for row in initial]
    for index, spec in enumerate(plan):
        try:
            before_step = read_all()
            if any(abs(before_step[i]['position'] - expected_positions[i]) > 2 or
                   before_step[i]['torque'] != initial[i]['torque'] or
                   before_step[i]['fault'] != 0 or before_step[i]['moving'] != 0
                   for i in range(5)):
                return outcome('step_verification_failed', 'pre-step axis state changed',
                               failed_step=index)
        except KeyboardInterrupt:
            return outcome('interrupted', 'interrupted before step; physical state unknown',
                           failed_step=index)
        except ServoTelemetryStale as error:
            return outcome('telemetry_stale', str(error), failed_step=index)
        except Exception as error:
            return outcome('communication_failed', str(error), failed_step=index)
        try:
            result = execute_one_step(adapter, spec['axis'], spec['target'], spec['bounds'],
                                      spec['safety'], spec['speed'], spec['max_drive'],
                                      spec['min_voltage'], spec['stall_seconds'], clock, sleep,
                                      outer_deadline=sequence_deadline)
        except KeyboardInterrupt:
            return outcome('interrupted', 'interrupted at step boundary; physical state unknown',
                           failed_step=index)
        results.append(result)
        if result['status'] != 'reached':
            return outcome('step_failed', result['status'], failed_step=index)
        try:
            current = read_all()
            expected_positions[spec['axis'] - 1] = spec['target']
            if any(current[i]['torque'] != initial[i]['torque'] or
                   current[i]['fault'] != 0 or current[i]['moving'] != 0 or
                   abs(current[i]['position'] - expected_positions[i]) > 2 for i in range(5)):
                return outcome('step_verification_failed', 'axis torque, fault or movement changed',
                               failed_step=index)
            row = current[spec['axis'] - 1]
            if row['position'] != spec['target'] or row['goal'] != spec['target']:
                return outcome('step_verification_failed', 'step position or goal mismatch',
                               failed_step=index)
        except KeyboardInterrupt:
            return outcome('interrupted', 'interrupted during step verification; physical state unknown',
                           failed_step=index)
        except ServoTelemetryStale as error:
            return outcome('telemetry_stale', str(error), failed_step=index)
        except Exception as error:
            return outcome('communication_failed', str(error), failed_step=index)

    try:
        all_final = read_all()
        final = dict((axis, all_final[axis - 1]) for axis in expected)
        if any(row['torque'] != initial[i]['torque'] or row['fault'] != 0 or
               row['moving'] != 0 or abs(row['position'] - expected_positions[i]) > 2
               for i, row in enumerate(all_final)):
            return outcome('final_verification_failed', 'final axis state mismatch', final_feedback=final)
        if any(row['position'] != expected[axis] or row['goal'] != expected[axis] or
               row['moving'] != 0 or row['fault'] != 0 or
               row['torque'] != initial[axis - 1]['torque'] for axis, row in final.items()):
            return outcome('final_verification_failed', 'final readback mismatch', final_feedback=final)
    except KeyboardInterrupt:
        return outcome('interrupted', 'interrupted during final check; physical state unknown')
    except ServoTelemetryStale as error:
        return outcome('telemetry_stale', str(error))
    except Exception as error:
        return outcome('communication_failed', str(error))
    return outcome('verified', 'final readback matches supplied targets; physical safety unverified',
                   final_feedback=final)
