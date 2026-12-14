"""Bounded single-axis motion primitive for a visual feedback controller.

This opens no device and has no calibration or automatic object recognition.
The caller must provide a calibrated target, joint limits and observation.
Onboard-only mode requires fresh, sequenced JPEG receives, but receive time
does not prove camera exposure freshness, depth or workspace clearance.
Returned encoder observations are not proof of clearance, successful
grasp, or a physical stop. SDK calls can block past their deadline.
"""
import math
import time
from .servo_hold import hold_current_position


def execute_joint_step(sdk, *, axis, target, bounds, max_step, camera_ok,
                       stop_event, record, timeout=5.0, stall_seconds=1.0,
                       max_drive=300, min_voltage=55, tolerance=1,
                       expected_axis_position=None, expected_axis_goal=None,
                       clock=time.monotonic, sleep=time.sleep, inactive_tolerances=None,
                       observation_mode='dual', onboard_frame=None, max_frame_age=1.0):
    """Move one arm axis, record feedback and replace active goal by actual.

    ``bounds`` and ``max_step`` are supplied by the caller and are not physical
    calibration. In dual mode ``camera_ok`` must reflect both cameras. In
    onboard mode ``onboard_frame`` must return a new sequenced JPEG receive
    and its monotonic receive time on each call. This does not prove exposure
    freshness or validate the physical path.
    A lost communication or a competing writer can leave the goal active.
    """
    attempted = False
    expected_goal = None
    last_position = None
    hold_goal = None

    def result(status, detail='', hold='not attempted'):
        return dict(status=status, detail=detail, hold=hold,
                    last_position=last_position, hold_goal=hold_goal, motion_command_attempted=attempted,
                    physical_path_verified=False, physical_stop_verified=False)

    if (type(axis) is not int or axis not in (1, 2, 3) or type(target) is not int or
        not isinstance(bounds, (tuple, list)) or len(bounds) != 2 or
        any(type(v) is not int for v in bounds) or not 0 <= bounds[0] <= target <= bounds[1] <= 1023 or
        type(max_step) is not int or not 1 <= max_step <= 100 or
        type(max_drive) is not int or not 1 <= max_drive <= 1023 or
        type(min_voltage) is not int or not 0 <= min_voltage < 100 or
        type(tolerance) is not int or not 0 <= tolerance <= 5 or
        (expected_axis_position is not None and type(expected_axis_position) is not int) or
        (expected_axis_goal is not None and type(expected_axis_goal) is not int) or
        (inactive_tolerances is not None and (not isinstance(inactive_tolerances,dict) or
         any(type(i) is not int or i not in (1,2,3,4,5) or type(v) is not int or not 0<=v<=4
             for i,v in inactive_tolerances.items()))) or
        observation_mode not in ('dual', 'onboard') or
        (observation_mode == 'dual' and not callable(camera_ok)) or
        (observation_mode == 'onboard' and not callable(onboard_frame)) or
        isinstance(max_frame_age, bool) or not isinstance(max_frame_age, (int, float)) or
        not math.isfinite(max_frame_age) or not 0 < max_frame_age <= 2.0 or
        not all(callable(x) for x in (record, clock, sleep, getattr(stop_event, 'is_set', None))) or
        any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0
            for v in (timeout, stall_seconds))):
        return result('invalid_request')
    inactive_tolerances=dict(inactive_tolerances or {})
    last_frame_sequence = None

    def observation_ok():
        nonlocal last_frame_sequence
        if observation_mode == 'dual':
            return camera_ok() is True
        try:
            frame = onboard_frame()
            now = clock()
            if not isinstance(frame, dict): return False
            jpeg, stamp, sequence = frame.get('jpeg'), frame.get('received_at'), frame.get('sequence')
            if (not isinstance(jpeg, bytes) or len(jpeg) < 5 or
                    not jpeg.startswith(b'\xff\xd8') or not jpeg.endswith(b'\xff\xd9') or
                    isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or
                    not math.isfinite(stamp) or not 0 <= now - stamp <= max_frame_age or
                    type(sequence) is not int or sequence < 0 or
                    (last_frame_sequence is not None and sequence <= last_frame_sequence)):
                return False
            last_frame_sequence = sequence
            return True
        except Exception:
            return False

    def read(i):
        started = clock()
        row = sdk.read_axis(i, clock, started + .5)
        if clock() - started > .5 or not isinstance(row, dict):
            raise RuntimeError('axis read exceeded deadline or returned invalid data')
        record(dict(kind='joint', axis=i, sample=dict(row), read_interval_s=(started, clock())))
        return row

    def rows():
        return {i: read(i) for i in range(1, 6)}

    def good(row):
        try:
            return (row['torque'] == 1 and row['fault'] == 0 and row['voltage'] > min_voltage and
                    (row['drive'] & 1023) < max_drive and 0 <= row['position'] <= 1023)
        except (KeyError, TypeError):
            return False

    def write(value):
        started = clock()
        sdk.write_word(axis, 42, value, clock, started + .5)
        if clock() - started > .5:
            raise RuntimeError('axis write exceeded deadline; effect unknown')

    def hold(status, detail):
        nonlocal last_position, hold_goal
        if not attempted:
            return result(status, detail)
        held = hold_current_position(sdk,axis,expected_goal,clock=clock)
        hold_goal = held.get('goal')
        if held['position'] is not None:last_position=held['position']
        if held['status']=='goal_readback':
            return result(status, detail, 'goal read back; physical stop unverified')
        if held['status']=='goal_readback_after_write_error':
            try: sdk.recovery_required = True
            except Exception: pass
            return result('communication_failed',held['error'],'goal read back; physical stop unverified')
        try: sdk.recovery_required = True
        except Exception: pass
        return result(status, detail, 'unconfirmed')

    try:
        if getattr(sdk, 'recovery_required', True) or sdk.verify_codec().get('ok') is not True:
            return result('precondition_failed', 'SDK codec or recovery state')
        if stop_event.is_set(): return result('stopped')
        if not observation_ok(): return result('observation_unavailable')
        initial = rows()
        if not all(good(r) and not r['moving'] for r in initial.values()):
            return result('precondition_failed', 'axis state or motion')
        start = initial[axis]['position']
        last_position = start
        if ((expected_axis_position is not None and abs(start - expected_axis_position) > 1) or
                (expected_axis_goal is not None and initial[axis]['goal'] != expected_axis_goal)):
            return result('precondition_failed', 'axis differs from planned observation')
        if not bounds[0] <= start <= bounds[1] or abs(target - start) > max_step:
            return result('invalid_request', 'step exceeds limits')
        if stop_event.is_set(): return result('stopped')
        if not observation_ok(): return result('observation_unavailable')
        final = rows()
        for i in final:
            if (not good(final[i]) or final[i]['moving'] or final[i]['goal'] != initial[i]['goal'] or
                    abs(final[i]['position'] - initial[i]['position']) > (1 if i == axis else inactive_tolerances.get(i,3))):
                return result('precondition_failed', 'axis changed before command')
        record(dict(kind='command_intent', axis=axis, address=42, value=target, time=clock()))
        if stop_event.is_set(): return result('stopped')
        if not observation_ok(): return result('observation_unavailable')
        final = rows()
        for i in final:
            if (not good(final[i]) or final[i]['moving'] or final[i]['goal'] != initial[i]['goal'] or
                    abs(final[i]['position'] - initial[i]['position']) > (1 if i == axis else inactive_tolerances.get(i,3))):
                return result('precondition_failed', 'axis changed after observation')
        if stop_event.is_set(): return result('stopped')
        expected_goal = target
        attempted = True
        started = last_progress = clock()
        write(target)
        record(dict(kind='command_returned', axis=axis, address=42, value=target, time=clock()))
        best = abs(target - start)
        while True:
            if stop_event.is_set(): return hold('stopped', 'operator stop')
            if clock() - started >= timeout:return hold('timeout', 'motion deadline')
            if not observation_ok(): return hold('observation_unavailable', 'camera unavailable')
            if stop_event.is_set(): return hold('stopped', 'operator stop')
            if clock() - started >= timeout:return hold('timeout', 'motion deadline')
            observed = rows()
            if stop_event.is_set(): return hold('stopped', 'operator stop')
            if clock() - started >= timeout:return hold('timeout', 'motion deadline')
            row = observed[axis]
            last_position = row['position']
            if (not all(good(r) for r in observed.values()) or row['goal'] != target or
                    not bounds[0] <= row['position'] <= bounds[1] or
                    any(observed[i]['moving'] or observed[i]['goal'] != initial[i]['goal'] or
                        abs(observed[i]['position'] - initial[i]['position']) > inactive_tolerances.get(i,3)
                        for i in observed if i != axis)):
                return hold('feedback_mismatch', 'axis state changed')
            error = abs(target - row['position'])
            if error <= tolerance and not row['moving']:
                return hold('target_observed', 'encoder target observed')
            now = clock()
            if error < best:
                best, last_progress = error, now
            if now - last_progress >= stall_seconds:
                return hold('stalled', 'no encoder progress')
            if now - started >= timeout:
                return hold('timeout', 'motion deadline')
            sleep(.05)
    except Exception as exc:
        return hold('communication_failed', str(exc))
