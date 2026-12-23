"""Server-operated arc shelves. Only local measurements can supply servo goals.

The controller is created explicitly by a commissioned owner, never on import.
The camera observer must report evidence from the actual frame, including the
fixed slot reference while the object is moving. See ARC_SHELF.md.
"""
from copy import deepcopy
import time

from .. import arm
from ..tools import teach_shelf
from .onboard_command_cycle import OnboardCommandCycle
from .onboard_servo_stages import OnboardServoStages
from .servo_init_controller import plan_motion
from .target_binding import validate_target


def _between(value, bounds):
    return type(value) is int and bounds[0] <= value <= bounds[1]


def _interval(pair):
    return (isinstance(pair, (tuple, list)) and len(pair) == 2 and
            all(type(v) is int for v in pair) and 0 <= pair[0] < pair[1] <= 1023)


def _require_contact(rows, grip):
    if rows[4]['goal'] != grip['goal'] or not _between(rows[4]['position'], grip['contact']):
        raise ValueError('lost gripper contact')


class ArcShelfController(OnboardServoStages):
    """One instance per servo owner, driven by one OnboardCommandCycle."""

    def __init__(self, sdk, stop, robot, calibration, observe_target,
                 clock=time.monotonic, sleep=time.sleep, record=None, permitted=None):
        cal = deepcopy(calibration)
        if (not isinstance(cal, dict) or cal.get('robot') != robot or
                cal.get('measured') is not True or not callable(observe_target) or
                not callable(permitted)):
            raise ValueError('measured robot profile, live permit and frame observer required')
        super().__init__(sdk, stop, calibration=cal, observe_target=observe_target,
                         clock=clock, sleep=sleep, record=record)
        self.permitted = permitted
        self.bounds = cal.get('bounds')
        self.high = cal.get('lift_q2')
        self.step = cal.get('step_ticks')
        self.speeds = cal.get('speeds')
        self.grips = cal.get('grips')
        if (not isinstance(self.bounds, dict) or
                not isinstance(self.speeds, dict) or
                not all(_between(self.speeds.get(k), (1, 1023)) for k in '12345') or
                not all(_interval(self.bounds.get(k)) for k in '12345') or
                not _between(self.high, self.bounds['2']) or not _between(self.step, (1, 10)) or
                not isinstance(self.grips, dict) or not self.grips):
            raise ValueError('invalid axis limits, lift height, step or grips')
        for grip in self.grips.values():
            if (not isinstance(grip, dict) or not _interval(grip.get('contact')) or
                    not _between(grip.get('goal'), self.bounds['4']) or
                    not grip['goal'] <= grip['contact'][0] < grip['contact'][1] <= self.bounds['4'][1]):
                raise ValueError('invalid measured gripper limits')
        self.poses = {}
        for row in teach_shelf.history(robot):
            if row['action'] in ('grasp', 'place'):
                self.poses[row['shelf'], row['slot'], row['action']] = dict(row['ticks'])
        if not self.poses:
            raise ValueError('no taught arc shelf poses')
        for (_, _, action), pose in self.poses.items():
            if (any(not _between(pose[k], self.bounds[k]) for k in '12345') or
                    pose['2'] + 5 >= self.high or
                    (action == 'grasp' and any(pose['4'] <= g['contact'][1] + 5
                                               for g in self.grips.values()))):
                raise ValueError('taught pose outside measured working range')
        self._settled_at = float('-inf')
        self._cargo = None

    def _check(self, sample):
        if (self.stop.is_set() or self.sdk.recovery_required or self.permitted() is not True or
                sample.get('cancelled', lambda: False)()):
            raise RuntimeError('stopped or bus unavailable')

    def _rows(self, sample):
        self._check(sample)
        rows = self._stationary()
        self._check(sample)
        for i, row in rows.items():
            if not all(_between(row[k], self.bounds[str(i)]) for k in ('position', 'goal')):
                raise ValueError('axis outside measured limits')
            if row['speed'] != self.speeds[str(i)]:
                raise ValueError('unverified servo speed')
            if i != 4 and abs(row['position'] - row['goal']) > 5:
                raise ValueError('axis not holding goal')
        return rows

    def _check_lift_feedback(self, name, rows, grip):
        _require_contact(rows, grip)
        # _rows already checked that the shoulder is holding its reported goal.
        if name == 'verify_lift' and rows[2]['goal'] != self.high:
            raise ValueError('lift goal changed')

    def _evidence(self, name, cmd, sample, after_step=False):
        """Never reuse a pre-motion frame to certify a later waypoint."""
        frame = sample
        deadline = self.clock() + 1.0
        while True:
            self._check(sample)
            if (frame is not None and frame['sequence'] > self._sequence and
                    frame['received_at'] >= self._settled_at):
                break
            if self.clock() >= deadline:
                raise RuntimeError('no new frame after motion')
            self.sleep(.01)
            frame = sample['latest_frame']()
        obs = self.observe_target(frame, dict(cmd))
        if name in ('lift', 'verify_lift'):
            # The grip can slip while waiting for or processing the frame.
            # Include this readback in the frame freshness budget below.
            self._check_lift_feedback(name, self._rows(sample), self.grips[cmd['item']])
        cal = dict(self.calibration, sequence=frame['sequence'])
        self._sequence = frame['sequence']
        # An increment controls servo resolution, not the instant of separation.
        stage = name
        if after_step and name == 'lift':
            stage = 'lift_progress'
        if after_step and name == 'release' and obs.get('carrying') is None:
            stage = 'verify_release'
        if (not validate_target(cmd, obs, cal, stage=stage) or
                not 0 <= self.clock() - frame['received_at'] <= .5 or
                obs.get('path_clear') is not True):
            raise ValueError('target or path unconfirmed')
        if name in ('approach', 'close', 'release') and obs.get('aligned') is not True:
            raise ValueError('alignment unconfirmed')
        if name in ('verify_support', 'release') and obs.get('supported') is not True:
            raise ValueError('support unconfirmed')
        if stage in ('lift', 'lift_progress', 'verify_lift', 'verify_held',
                     'lower', 'verify_support', 'release'):
            if obs.get('gripped') is not True:
                raise ValueError('grip unconfirmed')
        elif stage != 'close' and (obs.get('gripped') is not False or obs['carrying'] is not None):
            raise ValueError('empty gripper unconfirmed')
        self._check(sample)
        return obs

    def _move(self, rows, moves, sample, refresh, grip=None, maintain_contact=False):
        """Ramp one axis at a time. A readback alone never verifies the cargo."""
        stepped = False
        for axis, goal in moves:
            current = [rows[i]['position'] for i in range(1, 6)]
            lo, hi = self.bounds[str(axis)]
            points = plan_motion(current, axis, goal, lo, hi, self.step)
            for point in points:
                if refresh is not None and stepped:
                    refresh(axis)
                target = point[axis - 1]
                self._check(sample)
                self.sdk.write_word(axis, 42, target, self.clock, self.clock() + .5)
                stepped = True
                self.sleep(.04)
                after = self._rows(sample)
                if maintain_contact:
                    _require_contact(after, grip)
                row = after[axis]
                contact = (axis == 4 and goal == grip['goal'] and target <= grip['contact'][1]
                           and _between(row['position'], grip['contact']))
                if (row['goal'] != target or
                        (abs(row['position'] - target) > 5 and not contact) or
                        any(after[i]['goal'] != rows[i]['goal'] or
                            abs(after[i]['position'] - rows[i]['position']) > 4
                            for i in rows if i != axis)):
                    raise RuntimeError('unexpected servo feedback')
                rows = after
                self._settled_at = self.clock()
        return rows

    def move_pose(self, angles):
        """Only measured elevated camera orientations may move the base or tilt."""
        rows = self._rows({})
        moves = [(i, round(arm.RAW_CENTER + angles[str(i)] * arm.RAW_PER_DEG))
                 for i in (1, 5)]
        if all(abs(rows[i]['position'] - p) <= 5 for i, p in moves):
            return
        if (abs(rows[2]['position'] - self.high) > 5 or
                [p for i, p in moves] not in self.calibration.get('camera_poses', []) or
                any(not _between(p, self.bounds[str(i)]) for i, p in moves)):
            raise RuntimeError('uncommissioned camera path or insufficient clearance')
        self._move(rows, moves, {}, None)

    def run_stage(self, name, cmd, sample):
        """Resolve the same measured slot for every stage, including verification."""
        try:
            op = cmd['op']
            allowed = {'pick': OnboardCommandCycle.PICK, 'place': OnboardCommandCycle.PLACE}
            if name not in allowed[op] or self._cargo != (cmd['item'] if op == 'place' else None):
                raise ValueError('unexpected stage or cargo')
            key = (cmd['shelf'], cmd['slot'])
            grasp = self.poses[key + ('grasp',)]
            pose = grasp
            if op == 'place':
                pose = self.poses.get(key + ('place',))
                if pose is None and self.calibration.get('place_at_grasp') is True:
                    pose = grasp
                if pose is None:
                    raise ValueError('no taught destination')
            grip = self.grips[cmd['item']]
            rows = self._rows(sample)
            if name in ('lift', 'verify_lift'):
                self._check_lift_feedback(name, rows, grip)
            elif name in ('verify_held', 'lower', 'verify_support', 'release'):
                _require_contact(rows, grip)
            obs = self._evidence(name, cmd, sample)
            high = [(2, self.high)]
            aim = [(1, pose['1']), (3, pose['3']), (5, pose['5'])]
            down = [(2, pose['2'])]
            moves = {
                'raise_clearance': high,
                'find_target': aim,
                'align': [(4, grasp['4'])],
                'approach': down,
                'close': [(4, grip['goal'])],
                'lift': high,
                'lower': high + aim,
                'release': [(4, grasp['4'])],
                'retreat': high,
            }.get(name, [])
            if name == 'find_target' and abs(rows[2]['position'] - self.high) > 5:
                raise ValueError('insufficient clearance')
            if name in ('close', 'release', 'verify_support', 'lift'):
                if any(abs(rows[i]['position'] - p) > 5 for i, p in aim + down):
                    raise ValueError('not at taught pose')
            separated = False

            def refresh(axis):
                nonlocal separated
                seen = self._evidence(name, cmd, sample, after_step=True)
                if name == 'lift':
                    # A return to the original state could mean the item slipped.
                    if separated and seen['carrying'] is None:
                        raise ValueError('lost cargo during lift')
                    separated = seen['carrying'] is not None
                if name == 'lower' and axis == 2 and seen.get('aligned') is not True:
                    raise ValueError('destination not aligned')

            rows = self._move(rows, moves, sample, refresh, grip, maintain_contact=name == 'lift')
            if name == 'lower':
                refresh(2)
                self._move(rows, down, sample, refresh, grip)
            confirmed = name in ('verify_lift', 'verify_release')
            if confirmed:
                if abs(rows[2]['position'] - self.high) > 5:
                    raise ValueError('arm not raised')
                self._cargo = obs['carrying']
            return dict(status='observed', independently_confirmed=confirmed)
        except Exception as exc:
            self.record(dict(kind='arc_stage_failed', stage=name, reason=str(exc)))
            return dict(status='unknown', reason=str(exc))
