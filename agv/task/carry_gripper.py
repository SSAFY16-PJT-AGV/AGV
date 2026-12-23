"""Axis-4 controller for item-specific, commissioned gripper profiles.

The bus is supplied by the arm owner; importing this module opens no device.
Position feedback only confirms a bounded gripper movement, not that an item
has been grasped or released. Independent evidence is still required.
"""
import time
from copy import deepcopy

from .servo_hold import hold_current_position


def _tick(value):
    return type(value) is int and 0 <= value <= 1023


def validate_profiles(profiles):
    if not isinstance(profiles, dict):
        raise ValueError('item gripper profiles must be a dictionary')
    for item, profile in profiles.items():
        if (not isinstance(item, str) or not item or not isinstance(profile, dict) or
                profile.get('verified') is not True):
            raise ValueError('every configured item needs a verified profile')
        low, high = profile.get('min_tick'), profile.get('max_tick')
        opened, closed = profile.get('open_tick'), profile.get('close_tick')
        contact = profile.get('close_contact')
        if (not all(_tick(v) for v in (low, high, opened, closed)) or
                not low <= closed < opened <= high or
                not isinstance(contact, (tuple, list)) or len(contact) != 2 or
                not all(_tick(v) for v in contact) or
                not closed <= contact[0] <= contact[1] <= opened or
                type(profile.get('speed')) is not int or not 1 <= profile['speed'] <= 30):
            raise ValueError('invalid gripper profile for ' + item)
    return profiles


class CarryGripper:
    """Move only the gripper and monitor all five axes while it moves."""

    def __init__(self, sdk, stop, live, profiles, clock=time.monotonic, sleep=time.sleep):
        if not all(callable(f) for f in (live, clock, sleep)):
            raise ValueError('live permit and clock required')
        self.sdk, self.stop, self.live = sdk, stop, live
        self.profiles = validate_profiles(deepcopy(profiles))
        self.clock, self.sleep = clock, sleep
        self.hold_permitted = lambda: False

    def bind_hold_permit(self, permit):
        if not callable(permit):
            raise ValueError('bus ownership permit must be callable')
        self.hold_permitted = permit

    def validate(self, cmd):
        return (isinstance(cmd, dict) and cmd.get('op') in ('pick', 'place') and
                isinstance(cmd.get('item'), str) and cmd['item'] in self.profiles)

    def held(self, cmd):
        """Check measured gripper contact, not the presence of an object."""
        if not self.validate(cmd):
            return False
        profile = self.profiles[cmd['item']]
        row = self._read(4)
        return (row['goal'] == profile['close_tick'] and
                profile['close_contact'][0] <= row['position'] <= profile['close_contact'][1])

    def _read(self, axis):
        row = self.sdk.read_axis(axis, self.clock, self.clock() + .5)
        fields = ('position', 'goal', 'speed', 'torque', 'fault', 'moving', 'drive', 'voltage')
        if (not isinstance(row, dict) or any(type(row.get(k)) is not int for k in fields) or
                not _tick(row['position']) or not _tick(row['goal']) or row['torque'] != 1 or
                row['fault'] != 0 or row['moving'] not in (0, 1) or
                (row['drive'] & 1023) >= 360 or row['voltage'] <= 55):
            raise RuntimeError('invalid servo feedback')
        return row

    def __call__(self, action, cmd, sample, live):
        if (not self.validate(cmd) or action not in ('open', 'close') or
                (cmd['op'] == 'place' and action != 'open') or
                not callable(live)):
            raise ValueError('gripper action or item not commissioned')
        profile = self.profiles[cmd['item']]
        goal = profile['close_tick' if action == 'close' else 'open_tick']
        low, high, speed = profile['min_tick'], profile['max_tick'], profile['speed']

        def permitted():
            return (not self.stop.is_set() and not self.sdk.recovery_required and
                    self.live() is True and live() is True)

        if not permitted():
            raise RuntimeError('motion permit withdrawn')
        baseline = {i: self._read(i) for i in range(1, 6)}
        start_pos = baseline[4]['position']
        if (any(r['moving'] for r in baseline.values()) or not low <= start_pos <= high):
            raise RuntimeError('gripper not stationary or outside its measured interval')
        attempted = False
        try:
            self.sdk.write_word(4, 46, speed, self.clock, self.clock() + .5)
            if not permitted():
                raise RuntimeError('motion permit withdrawn')
            attempted = True
            self.sdk.write_word(4, 42, goal, self.clock, self.clock() + .5)
            start = last = self.clock()
            best = abs(start_pos - goal)
            while self.clock() - start < 20:
                self.sleep(.1)
                if not permitted():
                    raise RuntimeError('motion permit withdrawn')
                rows = {i: self._read(i) for i in range(1, 6)}
                active = rows[4]
                if (active['goal'] != goal or active['speed'] != speed or
                        not low <= active['position'] <= high or
                        any(rows[i]['moving'] or rows[i]['goal'] != baseline[i]['goal'] or
                            abs(rows[i]['position'] - baseline[i]['position']) > 8
                            for i in (1, 2, 3, 5))):
                    raise RuntimeError('unexpected gripper feedback')
                error = abs(active['position'] - goal)
                if error < best:
                    best, last = error, self.clock()
                if not active['moving'] and self.clock() - last >= 1:
                    position = active['position']
                    reached = abs(position - goal) <= 3
                    if action == 'close':
                        reached = profile['close_contact'][0] <= position <= profile['close_contact'][1]
                    if reached:
                        return True
                    raise RuntimeError('gripper did not reach verified range')
                if self.clock() - last >= 1 and active['moving']:
                    raise RuntimeError('gripper stalled')
            raise RuntimeError('gripper timed out')
        except Exception:
            if attempted:
                try:
                    if self.hold_permitted() is True:
                        held = hold_current_position(self.sdk, 4, goal, clock=self.clock)
                        if held['status'] != 'goal_readback':
                            self.sdk.recovery_required = True
                    else:
                        self.sdk.recovery_required = True
                except Exception:
                    self.sdk.recovery_required = True
            raise
