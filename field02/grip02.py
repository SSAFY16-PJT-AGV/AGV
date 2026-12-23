"""Opt-in test of an empty physical-2 gripper. No port, camera or launcher here.

The caller must check the actual robot identity, lock out driving and other
arm tasks, and supply the SDK and exclusive() from teach_shelf.read_bus().
Bind one fresh operator approval to one invocation. permitted() must fail
on cancellation, loss of supervision or expiry. Neither feedback nor this
function can verify physical clearance or guarantee a stop on a blocked bus.
"""
import time

from agv.task.field_owner import validate_rows
from agv.task.servo_hold import hold_current_position
from agv.task.servo_init_controller import REQUIRED_SAFETY, plan_motion
from agv.tools.teach_shelf import read_positions


_REST = (497, 474, 484, 651, 627)
_SPEED = 20
_OTHER = (1, 2, 3, 5)
_FIELDS = ('position', 'goal', 'speed', 'moving', 'voltage', 'drive', 'torque', 'fault')
GRIP_CONFIRMATIONS = tuple(k for k in REQUIRED_SAFETY if k != 'exclusive_bus') + (
    'empty', 'stationary', 'grip_once', 'enable_axis4')


def empty_grip_test(sdk, exclusive, *, consent=None, permitted=None):
    """Close by 30 ticks, then reopen. Return encoder evidence only.

    consent must identify robot physical-2 and attest each GRIP_CONFIRMATIONS
    item with a literal True. Enabling axis 4 includes setting speed 20 and
    leaving it energized at the end. No torque release, homing or automatic
    recovery. An interrupted test never continues with the return stroke.
    """
    result = dict(status='blocked', reason='', writes_attempted=False,
                  motion_attempted=False, hold='not_attempted', samples=[],
                  physical_stop_verified=False, grasp_verified=False)
    if (not isinstance(consent, dict) or consent.get('robot') != 'physical-2'
            or not all(consent.get(k) is True for k in GRIP_CONFIRMATIONS)
            or consent.get('exclusive_bus', True) is not True
            or not callable(exclusive) or not callable(permitted)):
        result['reason'] = 'missing operator approval'
        return result

    def require(ok, reason):
        if not ok:
            raise RuntimeError(reason)

    start = time.monotonic()
    deadline = start + 9.
    active_goal = None
    initial = None

    def check():
        require(permitted() is True and exclusive() is True, 'supervision or ownership lost')
        require(sdk.recovery_required is False, 'recovery required')
        require(time.monotonic() < deadline, 'test deadline')

    def snapshot(torque, speed, goal, stationary=True):
        check()
        rows = read_positions(sdk, exclusive)
        check()
        for axis, row in rows.items():
            require(all(type(row[key]) is int for key in _FIELDS), 'invalid servo data')
            require(row['fault'] == 0 and row['voltage'] > 55
                    and 0 <= row['drive'] <= 2047 and (row['drive'] & 1023) < 300,
                    'servo fault or electrical limit')
            if axis in _OTHER:
                require(row['moving'] == 0 and row['position'] == _REST[axis-1]
                        and row['torque'] == int(axis == 1)
                        and (axis != 1 or row['goal'] == 495), 'other axis changed')
                if initial is not None:
                    require((row['goal'], row['speed']) == initial[axis], 'other command changed')
        r = rows[4]
        require(r['torque'] == torque and r['speed'] == speed and r['goal'] == goal
                and 621 <= r['position'] <= 651 and r['moving'] in (0, 1),
                'gripper state mismatch')
        if stationary:
            validate_rows(rows)
            require(r['position'] == goal, 'gripper not settled')
        result['samples'].append(dict(seconds=round(time.monotonic() - start, 3),
                                      position=r['position'], goal=goal, moving=r['moving'],
                                      torque=torque, speed=speed))
        return rows

    def hold_allowed(row):
        # Cancellation permits only a hold on our own healthy, bounded axis.
        return (exclusive() is True and all(type(row.get(k)) is int for k in _FIELDS)
                and row['speed'] == _SPEED and 621 <= row['position'] <= 651
                and row['voltage'] > 55 and 0 <= row['drive'] <= 2047
                and (row['drive'] & 1023) < 300)

    try:
        check()
        require(sdk.verify_codec().get('ok') is True, 'unverified SDK')
        for index in range(3):
            if index:
                time.sleep(.08)
            rows = snapshot(0, 0, 651)
            if initial is None:
                initial = {i: (rows[i]['goal'], rows[i]['speed']) for i in _OTHER}
                require(not getattr(sdk, '_grip02_used', False), 'already used')
        check()
        sdk._grip02_used = True
        result['writes_attempted'] = True
        sdk.write_word(4, 46, _SPEED, time.monotonic, time.monotonic() + .5)
        snapshot(0, _SPEED, 651)
        check()
        sent = time.monotonic()
        require(sdk.packet.write1ByteTxRx(sdk.port, 4, 40, 1) == (0, 0)
                and time.monotonic() - sent < .5, 'torque enable unconfirmed')
        time.sleep(.1)
        snapshot(1, _SPEED, 651)

        closing = plan_motion(_REST, 4, 621, 621, 651, 10)
        opening = plan_motion(closing[-1], 4, 651, 621, 651, 10)
        previous = 651
        for waypoint in closing + opening:
            target = waypoint[3]
            snapshot(1, _SPEED, previous)
            check()
            result['motion_attempted'] = True
            active_goal = target  # a failed write may still have reached the servo
            until = min(deadline, time.monotonic() + 1.2)
            sdk.write_word(4, 42, target, time.monotonic, time.monotonic() + .5)
            while True:
                row = snapshot(1, _SPEED, target, stationary=False)[4]
                require(time.monotonic() < until, 'motion timeout')
                pos = row['position']
                require(min(previous, target) <= pos <= max(previous, target),
                        'unexpected motion')
                previous = pos
                if row['moving'] == 0 and pos == target:
                    break
                time.sleep(.04)
            time.sleep(.04)
            snapshot(1, _SPEED, target)
            active_goal = None
        result['status'] = 'encoder_returned'
    except BaseException as error:
        result['reason'] = str(error) if type(error) is RuntimeError else type(error).__name__
        if result['writes_attempted']:
            result['status'] = 'unconfirmed'
            if active_goal is not None:
                result['hold'] = 'unconfirmed'
                try:
                    if exclusive() is True:
                        result['hold'] = hold_current_position(
                            sdk, 4, active_goal, authorize=hold_allowed)['status']
                except Exception:
                    pass
            sdk.recovery_required = True
        if not isinstance(error, Exception):
            raise
    return result
