"""One bounded axis-4 close step at a freshly observed, bounded pose.

This experimental path does not infer clearance, contact, force or grasp.
SDK and camera callbacks can block; a readback does not prove a physical stop.
The caller must independently supervise the workcell and the stop mechanism.
"""
import threading
import time

from .servo_hold import hold_current_position


def close_step(sdk, *, target, camera_ok, stop_event,
               expected_position=477, expected_goal=477,
               clock=time.monotonic, sleep=time.sleep, expected_axes=None):
    """Attempt one measured 16-tick gripper step at the observed arm pose."""
    attempted = False
    last_position = None
    hold_goal = None
    baseline = None

    def result(status, detail='', hold='not attempted'):
        return dict(status=status, detail=detail, hold=hold,
                    last_position=last_position, hold_goal=hold_goal, motion_command_attempted=attempted,
                    grasp_verified=False, physical_stop_verified=False,
                    clearance_verified=False)

    def camera_available():
        try:
            return camera_ok() is True
        except Exception:
            return False

    def read(axis):
        started = clock()
        row = sdk.read_axis(axis, clock, started + .5)
        if clock() > started + .5 or not isinstance(row, dict):
            raise RuntimeError('axis read invalid or late')
        return row

    def read_all():
        return {i: read(i) for i in range(1, 6)}

    def healthy(rows):
        try:
            return all(r['torque'] == 1 and r['fault'] == 0 and
                       r['voltage'] > 55 and (r['drive'] & 1023) < 300 and
                       0 <= r['position'] <= 1023 for r in rows.values())
        except (KeyError, TypeError):
            return False

    def expected_pose(rows):
        if not isinstance(expected_axes, dict) or set(expected_axes) != {1, 2, 3, 5}:
            return False
        bounds = {1: (494, 648), 2: (300, 410), 3: (550, 554), 5: (814, 819)}
        for i in (1, 2, 3, 5):
            item = expected_axes[i]
            if (not isinstance(item, dict) or type(item.get('position')) is not int or
                    type(item.get('goal')) is not int or
                    not bounds[i][0] <= item['position'] <= bounds[i][1] or
                    not bounds[i][0] <= item['goal'] <= bounds[i][1] or
                    not bounds[i][0] <= rows[i]['position'] <= bounds[i][1] or
                    abs(item['position']-item['goal']) > (4 if i == 5 else 2) or
                    rows[i]['goal'] != item['goal'] or
                    abs(rows[i]['position']-item['position']) > (4 if i == 5 else 1)):
                return False
        return True

    def others_stable(rows):
        return all(not rows[i]['moving'] and rows[i]['goal'] == baseline[i]['goal'] and
                   abs(rows[i]['position'] - baseline[i]['position']) <= (4 if i == 5 else 2)
                   for i in (1, 2, 3, 5))

    def stop_and_hold(status, detail):
        nonlocal last_position, hold_goal
        held = hold_current_position(sdk, 4, target, clock=clock)
        hold_goal = held.get('goal')
        if held['position'] is not None:
            last_position = held['position']
        if held['status'] == 'goal_readback':
            return result(status, detail, 'goal read back; physical stop unverified')
        try:
            sdk.recovery_required = True
        except Exception:
            pass
        return result(status, detail, 'hold unconfirmed')

    if (any(type(x) is not int for x in (target, expected_position, expected_goal)) or
            not 416 <= expected_position <= 479 or not 414 <= expected_goal <= 479 or
            abs(expected_position - expected_goal) > 2 or
            target != expected_position - 16 or target < 400 or
            not isinstance(stop_event, threading.Event) or
            not all(callable(x) for x in (camera_ok, clock, sleep))):
        return result('precondition_failed', 'invalid step')
    if stop_event.is_set():
        return result('stopped')

    try:
        if getattr(sdk, 'recovery_required', True) or sdk.verify_codec().get('ok') is not True:
            return result('precondition_failed', 'SDK recovery or codec')
        for index in range(3):
            if stop_event.is_set():
                return result('stopped')
            if not camera_available():
                return result('observation_unavailable')
            rows = read_all()
            last_position = rows[4]['position']
            if (not healthy(rows) or not expected_pose(rows) or
                    abs(last_position - expected_position) > 1 or
                    rows[4]['goal'] != expected_goal or
                    any(r['moving'] for r in rows.values()) or
                    not 1 <= rows[4]['speed'] <= 30 or
                    not 1 <= last_position - target <= 18):
                return result('precondition_failed', 'state differs from observed pose')
            if baseline is None:
                baseline = rows
            elif not others_stable(rows) or abs(last_position - baseline[4]['position']) > 1:
                return result('precondition_failed', 'state changed before command')
            if index < 2:
                sleep(.1)
        if stop_event.is_set():
            return result('stopped')
        if not camera_available():
            return result('observation_unavailable')
        final = read_all()
        last_position = final[4]['position']
        if (not healthy(final) or not expected_pose(final) or not others_stable(final) or
                final[4]['goal'] != expected_goal or final[4]['moving'] or
                abs(last_position - expected_position) > 1 or
                not 1 <= final[4]['speed'] <= 30 or
                abs(last_position - baseline[4]['position']) > 1 or
                not 1 <= last_position - target <= 18):
            return result('precondition_failed', 'state changed immediately before command')
        if stop_event.is_set():
            return result('stopped')
        if not camera_available():
            return result('observation_unavailable')
        attempted = True
        started = clock()
        sdk.write_word(4, 42, target, clock, started + .5)
        if clock() > started + .5:
            return stop_and_hold('communication_failed', 'goal write deadline exceeded')
        deadline = clock() + 4
        last_progress = clock()
        best = last_position
        settled = 0
        while clock() < deadline:
            if stop_event.is_set():
                return stop_and_hold('stopped', 'stop requested')
            if not camera_available():
                return stop_and_hold('observation_unavailable', 'camera unavailable')
            rows = read_all()
            grip = rows[4]
            last_position = grip['position']
            if (not healthy(rows) or not expected_pose(rows) or not others_stable(rows) or
                    grip['goal'] != target or not target <= last_position <= 479):
                return stop_and_hold('feedback_mismatch', 'servo state changed')
            if last_position < best:
                best, last_progress = last_position, clock()
            if abs(last_position - target) <= 1 and not grip['moving']:
                settled += 1
                if settled >= 2:
                    return stop_and_hold('target_observed', 'encoder only')
            else:
                settled = 0
            if clock() - last_progress >= 1:
                return stop_and_hold('stalled', 'no encoder progress')
            sleep(.05)
        return stop_and_hold('timeout', 'close deadline')
    except Exception as exc:
        try:
            sdk.recovery_required = True
        except Exception:
            pass
        if attempted:
            return stop_and_hold('communication_failed', type(exc).__name__)
        return result('communication_failed', type(exc).__name__)
