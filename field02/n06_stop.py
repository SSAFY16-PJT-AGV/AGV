"""Single N06 stop condition for the team ExploreRunner. No device I/O.

The normal D06 route continues onto the spur. This observer terminates the
trial at its first confirmed left turn and never claims arrival at D06.
"""
import math


ZERO = (0., 0.)


class N06Stop(object):
    def __init__(self, runner):
        self.runner = runner
        self.terminal_reason = None
        self.entered_left = False
        if (runner.state != 'follow' or runner.mode != 'drive' or
                runner.ex.route != ['N06', 'D06'] or runner.ex.m.spur_parent('D06') != 'N06'
                or runner.ex.m.spur_side_at('N06', 'f') != 'left'):
            raise ValueError('Expected only the N06 to D06 approach')

    def _stop(self, reason):
        self.terminal_reason = reason
        self.runner.stop(reason)
        return ZERO

    def _left(self):
        spur = self.runner.ex.spur or {}
        pivot = self.runner._piv or {}
        return (spur.get('state') == 'entering' and spur.get('dir') == 'f'
                and spur.get('side') == 'left' and spur.get('node') == 'D06'
                and spur.get('parent') == 'N06' and pivot.get('kind') == 'spur_in'
                and pivot.get('side') == 'left')

    def step(self, frame, dt):
        if self.terminal_reason is not None:
            return ZERO
        r = self.runner
        if r.finished:
            return self._stop(r.finish_reason or 'runner_ended')
        if frame is None or not 0 < dt < .2 or r.ex.route != ['N06', 'D06']:
            return self._stop('invalid_frame_time_or_route')
        was_pivot = r.state == 'pivot'
        if was_pivot and (not self.entered_left or not self._left()):
            return self._stop('unexpected_turn')
        left, right = r.step(frame, dt)
        if r.finished:
            return self._stop(r.finish_reason or 'runner_ended')
        if not all(math.isfinite(v) for v in (left, right)):
            return self._stop('invalid_output')
        if was_pivot and r.state != 'pivot':
            if r.state == 'follow' and (left, right) == ZERO and self._left():
                return self._stop('n06_left_pivot_complete')
            return self._stop('turn_not_confirmed')
        if r.state == 'pivot':
            if not self._left() or left > 0 or right < 0 or abs(left + right) > 1e-6:
                return self._stop('unexpected_turn')
            self.entered_left = True
        elif (r.state != 'follow' or self.entered_left or r.lost_s > 0 or
              left < 0 or right < 0 or r.stall.stalled):
            return self._stop('unexpected_motion_or_line_loss')
        return left, right
