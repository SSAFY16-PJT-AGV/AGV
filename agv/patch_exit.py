"""Observe the destination patch leaving the bottom of the 320 x 240 drive image.

No actuator or clock. Call update() on consecutive fresh BGR frames. Only
'tracking' has a current visual target. Stop on the FIRST 'hold' and keep
observing while stationary. Both 'blocked' and 'arrived' are terminal.
'arrived' means a confirmed image exit, never a measured vehicle location.
"""
from collections import namedtuple

import numpy as np

from agv.linecam import analyze


_TeeSample = namedtuple('_TeeSample', 'bar_top bar_bottom right_median bottom')


def offset_analysis(frame, an, cfg):
    """Recheck the full strip between scan rows against the actual bright floor."""
    i = an.ctrl_idx
    indexes = range(i-3, i+2)
    empty = [j for j in indexes if not an.rows[j][1]]
    if (not cfg['line'].get('v_auto') or an.line_v is None
            or any(len(an.rows[j][1]) > 1 for j in indexes)):
        return an
    # A specular reflection on tape can cross the default 25% split.
    # Re-detect from pixels and require all previously measured rows to agree.
    local = dict(cfg, line=dict(cfg['line'], v_split=.42))
    b = analyze(frame,local)
    for j in indexes:
        old, new = an.rows[j][1], b.rows[j][1]
        if len(new) != 1:
            return an
        if old:
            # A reflection may mask one side of the original run. It must
            # remain contained in the newly detected strip, never switch lanes.
            width = an.widths[j][0]
            if abs(old[0]-new[0]) + width/2. > b.widths[j][0]/2. + 1.:
                return an
    ys = [b.rows[j][0] for j in indexes]
    xs = [b.rows[j][1][0] for j in indexes]
    if (any(not 44 <= x < an.w-44 for x in xs)
            or any(not 10 <= b.widths[j][0] <= 34 for j in indexes)
            or any(abs(x-y) > 7 for x,y in zip(xs,xs[1:]))):
        return an
    # Every intervening pixel row must have a dark centre and two bright shoulders.
    rows = np.arange(ys[0],ys[-1]+1)
    xx = np.rint(np.interp(rows,ys,xs)).astype(int)
    v = frame[rows,:,:].max(axis=2)
    def profile(lo, hi):
        return np.median(v[np.arange(len(rows))[:,None],xx[:,None]+np.arange(lo,hi)],axis=1)
    surround = np.minimum(profile(-32,-22),profile(22,32))
    if np.any(surround < 170) or np.any(profile(-4,5) > .65*surround):
        return an
    return b


class PatchExit:
    @classmethod
    def for_node(cls, cfg, graph, node, direction=None):
        """Select one destination colour from the map, independent of passing nodes."""
        colors = [k for k, v in graph.by_color.items() if v == node]
        if node not in ('N01','N02','N03','N04','N05','N06','N07','N08') or len(colors) != 1:
            raise ValueError('Unknown or ambiguous destination patch')
        detector = cls(cfg, colors[0], .02)
        detector._left_tee = (node == 'N03' and direction == 'f' and colors[0] == 'red'
                              and graph.spur_side_at(node, direction) == 'left')
        return detector

    def __init__(self, cfg, color='yellow', exit_fraction=.003):
        self.cfg = cfg
        self.patch = cfg['patch']
        if color not in self.patch['colors'] or not 0 < exit_fraction < self.patch['off_frac']:
            raise ValueError('Invalid destination colour or threshold')
        self.color = color
        self.exit_fraction = exit_fraction
        self.state = 'observe'
        self.reason = 'initial target frames required'
        self.fraction = 0.
        self.movement_detected = False
        self._previous = None
        self._visible = self._absent = 0
        self._peak = 0.
        self._baseline = self._last = None
        self._drops = self._down = 0
        self._edge = False
        self._left_tee = self._tee_used = False
        self._tee_previous = None

    def _tee_sample(self, an, mask, val, top, bottom):
        """Evidence of a left bar meeting an uninterrupted central stripe.

        Only consider a large patch. The unobstructed right half must span
        the same vertical region as the entire target. All coordinates here
        refer to the existing 320 x 240 drive view.
        """
        if (not self._left_tee or self._tee_used or self.fraction < .20
                or bottom - top < 68 or an.v_max is None):
            return None
        x = an.w // 2
        right = mask[:, x:].sum(axis=1)
        if min(mask[:, :x].sum(), right.sum()) < .08 * mask.size:
            return None
        dark = val <= an.v_max
        bar = np.flatnonzero(dark[:, x-42:x].all(axis=1))
        if not 8 <= len(bar) <= 42 or bar[-1] - bar[0] + 1 != len(bar):
            return None
        lo, hi = int(bar[0]), int(bar[-1])
        if (lo < 7 or hi + 7 > len(mask) or not dark[:, x-2:x+3].all()
                or mask[:, x+20:x+30].mean() < .9
                or mask[lo-7:lo-3, x-30:x-20].mean() < .9
                or mask[hi+3:hi+7, x-30:x-20].mean() < .9):
            return None
        right[right < 8] = 0
        a, middle, b = (np.searchsorted(right.cumsum(), right.sum() * np.array([.1, .5, .9]))
                        + an.h - len(mask)).tolist()
        if abs(a - top) > 12 or abs(b - bottom) > 8:
            return None
        return _TeeSample(lo + an.h - len(mask), hi + an.h - len(mask), middle, bottom)

    def _set(self, state, reason):
        self.state, self.reason = state, reason
        return state

    def _blocked(self, reason):
        return self._set('blocked', reason)

    @property
    def shrinking(self):
        return self._drops >= 2 and self.fraction <= self._peak - .012

    def update(self, frame, analysis=None):
        if self.state in ('blocked', 'arrived'):
            return self.state
        if (not isinstance(frame, np.ndarray) or frame.shape != (240, 320, 3)
                or frame.dtype != np.uint8):
            return self._blocked('invalid camera image')
        if self._previous is not None and np.array_equal(frame, self._previous):
            return self._blocked('repeated camera image')
        self._previous = frame.copy()
        an = analyze(frame, self.cfg) if analysis is None else analysis
        pc = self.patch
        hue, sat, val = an.patch_roi
        mask = np.zeros_like(hue, dtype=bool)
        for lo, hi in pc['colors'][self.color]:
            mask |= (hue >= lo) & (hue <= hi)
        mask &= (sat >= pc['s_min']) & (val >= pc['v_min'])
        # A few scattered pixels cannot establish a coherent floor boundary.
        counts = mask.sum(axis=1)
        counts[counts < 8] = 0
        area = int(counts.sum())
        self.fraction = area / float(mask.size)
        other = max((v for k, v in an.patch_fracs.items() if k != self.color), default=0.)
        if (other >= pc['on_frac'] or
                (other >= pc['off_frac'] and other >= self.fraction)):
            return self._blocked('conflicting patch color')
        if not any(row[1] for row in an.rows[an.ctrl_idx:]):
            return self._blocked('near line obscured')

        if self.fraction <= self.exit_fraction:
            if not self._visible:
                return self._blocked('no initial target')
            if not self._edge:
                return self._blocked('target lost before bottom exit')
            if area and counts[:-18].sum() > .5 * area and self.fraction >= .003:
                return self._blocked('remaining target outside bottom band')
            self._absent += 1
            if self._absent >= max(5, pc['off_frames']):
                return self._set('arrived', self.color + ' exited at bottom of image')
            return self._set('hold', 'confirm exit while stopped')

        if self._absent:
            return self._blocked('target reappeared while stopped')
        # The front edge can already be clipped by the lower border. Track
        # the trailing edge and median as well, using the team's actual ROI.
        top, middle, bottom = (np.searchsorted(counts.cumsum(), area * np.array([.1, .5, .9]))
                               + an.h - hue.shape[0]).tolist()
        tee = self._tee_sample(an, mask, val, top, bottom)
        if self.state == 'observe':
            if (self.fraction < pc['off_frac'] / 2 or
                    an.patch_fracs[self.color] < pc['off_frac'] / 2 or bottom - top < 6):
                return self._blocked('insufficient initial target')
            if self._baseline is None:
                self._baseline = (top, middle)
            if abs(top - self._baseline[0]) > 5 or abs(middle - self._baseline[1]) > 5:
                return self._blocked('unstable initial target')
        elif self._last:
            prev_top, prev_mid, prev_area = self._last
            # At the mapped tee, the black bar can move down through the
            # middle of the red area and shift its global median upwards.
            # For a single such jump require a stable opposite-side median,
            # stable outer bounds and both bar edges advancing together.
            old = self._tee_previous
            shift = middle - prev_mid
            corrected = (tee is not None and old is not None and -12 <= shift < -6
                         and old.bar_top <= middle <= old.bar_bottom
                         and tee.bar_top <= prev_mid <= tee.bar_bottom
                         and 0 < tee.bar_top - old.bar_top <= 16
                         and 0 < tee.bar_bottom - old.bar_bottom <= 16
                         and abs(tee.right_median - old.right_median) <= 3
                         and abs(tee.bottom - old.bottom) <= 3
                         and abs(top - prev_top) <= 3 and abs(self.fraction - prev_area) <= .02)
            if (not -6 <= top - prev_top <= 24 or (not -6 <= shift <= 24 and not corrected) or
                    (self.fraction < prev_area / 4 and prev_top < an.h - 18)):
                return self._blocked('abrupt target displacement or occlusion')
            if corrected:
                self._tee_used = True  # never count the bar as proof of movement
            else:
                self._down += int(top > prev_top)
                self._drops += int(self.fraction < prev_area - .001)
                self.movement_detected |= (self._down >= 2 and top >= self._baseline[0] + 6
                                           and middle >= self._baseline[1] + 3)

        self._tee_previous = tee
        self._visible += 1
        self._last = (top, middle, self.fraction)
        self._peak = max(self._peak, self.fraction)
        self._edge = (self.movement_detected and self._drops >= 2 and bottom >= an.h - 6
                      and top >= an.h - 18 and self.fraction <= min(pc['off_frac'], .6 * self._peak))
        if self._visible < max(3, pc['on_frames']):
            return self.state
        return self._set('tracking', self.color + ' visible')
