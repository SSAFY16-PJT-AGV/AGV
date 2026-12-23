"""Read-only physical-2 U-turn expectations and runner output history.

No automatic learning or actuation. A successful visual reacquisition alone
cannot verify a physical turn. Only the external approval step supplies a
profile for an uninterrupted, camera- and operator-checked trial.
"""
import math
import re
import time

import numpy as np


FIELDS = {'robot', 'side', 'verified', 'command', 'duration_s', 'trial_id'}


def verified_profile(cfg, side, recovery):
    """Ignore absent/unverified directions. Reject a damaged approved entry."""
    profiles = cfg.get('turn_profiles')
    profile = profiles.get(side) if isinstance(profiles, dict) else None
    if not isinstance(profile, dict) or profile.get('verified') is not True:
        return None
    robot = cfg.get('robot', {})
    duration = profile.get('duration_s')
    if (set(profile) != FIELDS or side not in ('left', 'right') or profile['side'] != side
            or robot.get('id') != 'physical-2' or profile['robot'] != 'physical-2'
            or robot.get('trim', 0.) != 0. or robot.get('invert_left', False) is not False
            or robot.get('invert_right', False) is not False
            or not isinstance(profile['trial_id'], str)
            or not re.fullmatch('[0-9a-f]{32}', profile['trial_id'])
            or profile['command'] != .22 or recovery['pivot_speed'] != profile['command']
            or type(duration) not in (float, int) or not .3 < duration <= 8.
            or not duration <= recovery['pivot_timeout_s']):
        raise ValueError('uturn_profile_invalid')
    return dict(profile)


class TurnTrace(object):
    """Measure only outputs returned by step(), after all fences and boosts.

    Each segment starts when the output changes. Wall duration starts with
    the first nonzero pair and ends at braking, not at pivot selection or
    at subsequent stationary confirmation. No motor acknowledgement is inferred.
    """
    def __init__(self, side, speed):
        self.side = side
        self.nominal = (-speed, speed) if side == 'left' else (speed, -speed)
        self.profile = None
        self.started = self.stopped = self.last = None
        self.segments = []
        self.count = 0
        self.boosted = False
        self.previous = None
        self.fresh = self.departed = False
        self.entering = False
        self.elapsed = 0.

    def issued(self, pair):
        if not any(pair):
            self.brake()
            return
        now = time.monotonic()
        if self.started is None:
            self.started = now
        if not self.segments or self.segments[-1]['command'] != list(pair):
            if self.segments:
                self._end_segment(now)
            self.segments.append(dict(command=list(pair), start_s=now-self.started, count=0))
        self.boosted |= tuple(pair) != self.nominal
        self.segments[-1]['count'] += 1
        self.count += 1
        self.last = now

    def _end_segment(self, now):
        current = self.segments[-1]
        current['duration_s'] = now-self.started-current['start_s']

    def brake(self):
        if self.started is not None and self.stopped is None:
            self.stopped = time.monotonic()
            self._end_segment(self.stopped)

    def report(self, success, reason):
        self.brake()
        if success and not self.count:
            success, reason = False, 'no_runner_output'
        return dict(msg='uturn_commands', robot='physical-2', side=self.side,
                    source='runner_output', success=success, reason=reason,
                    profile_trial_id=(self.profile or {}).get('trial_id'),
                    expected_s=(self.profile or {}).get('duration_s'),
                    command_count=self.count, boosted=self.boosted, segments=self.segments,
                    duration_s=0. if not self.count else self.stopped-self.started)

    def frame_fault(self, frame, dt):
        if (not 0 < dt < .15 or not isinstance(frame, np.ndarray)
                or frame.dtype != np.uint8 or frame.shape != (240, 320, 3)
                or np.array_equal(frame, self.previous)):
            return 'uturn_profile_camera'
        self.previous = frame.copy()
        self.fresh = True
        return None

    def check(self, an, pivot, recovery, dt):
        """Return turn, brake or rejoin. Time limits can only veto motion."""
        if not self.fresh:
            return 'uturn_profile_camera'
        self.fresh = False
        if (pivot.get('kind') != 'uturn' or pivot['side'] != self.side
                or recovery['pivot_speed'] != self.profile['command']
                or not 0 < dt < .15):
            return 'uturn_profile_changed'
        if pivot['t'] >= min(8., recovery['pivot_timeout_s']):
            return 'uturn_profile_timeout'
        if self.started is not None and self.stopped is None:
            now = time.monotonic()
            if now-self.last >= .15:
                return 'uturn_profile_camera'
            self.elapsed = max(self.elapsed+dt, now-self.started)
        duration = self.profile['duration_s']
        if self.elapsed > duration + 1e-9:
            return 'uturn_profile_overshoot'

        i, center = an.ctrl_idx, an.w/2.
        row = an.rows[i][1]
        tolerance = center * min(recovery['pivot_center'], .15)
        aligned = len(row) == 1 and abs(row[0]-center) < tolerance
        if aligned:
            # An isolated control-row fragment is insufficient to rejoin.
            aligned = any(len(an.rows[j][1]) == 1 and abs(an.rows[j][1][0]-row[0]) <= 12
                          for j in (i-1, i+1) if 0 <= j < len(an.rows))
        if self.stopped is not None:
            return 'rejoin' if aligned else 'uturn_profile_lost_center'
        if self.started is None and not aligned:
            return 'uturn_profile_start_unaligned'
        if not pivot['empty']:
            if self.departed and aligned:
                return 'uturn_profile_no_clear_gap'
            self.departed |= not row or all(abs(x-center) >= tolerance for x in row)
            if self.elapsed > .3 and all(not runs for runs in an.raw):
                if an.mat_v is None or not 105 < an.mat_v < 245:
                    return 'uturn_profile_camera'
                pivot['empty'] = pivot['away'] = True
        elif len(row) > 1:
            return 'uturn_profile_ambiguous'
        elif row:
            # A left pivot brings the return stripe into view from the left.
            offset = (row[0]-center) * (1 if self.side == 'left' else -1)
            if offset >= tolerance:
                return 'uturn_profile_overshoot'
            if offset <= -tolerance:
                self.entering = True
            else:
                if self.elapsed < duration-min(.30, .10*duration)-1e-9:
                    return 'uturn_profile_premature'
                if not self.entering or not aligned:
                    return 'uturn_profile_ambiguous'
                return 'brake'
        # Never issue another frame of rotation beyond the verified duration.
        if (not math.isfinite(self.elapsed) or self.elapsed+dt > duration+1e-9
                or pivot['t']+dt > min(8., recovery['pivot_timeout_s'])):
            return 'uturn_profile_timeout'
        return 'turn'
