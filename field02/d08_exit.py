"""Front at D08, axle 110 mm behind it. One supervised left exit to E6."""
import cv2
import numpy as np
from agv.spur_start import Inward


class D08Departure(Inward):
    def __init__(self, graph, start):
        super().__init__(graph, start)
        if (start, self.parent, self.incoming, self.length, self.color) != (
                'D08', 'N08', 'E_D08~r', 148., 'skyblue'):
            raise ValueError('D08 map')
        self.top = self.bar = self.absent = self.elapsed = 0
        self.last = None
        self.pivot_at = self.length + 110.

    def report(self, geom, odo):
        return super().report(geom, max(0., odo - (self.pivot_at-self.length)))

    @staticmethod
    def _view(frame, center=160.):
        if not isinstance(frame, np.ndarray) or frame.shape != (240,320,3) or frame.dtype != np.uint8:
            return None
        h,s,v = cv2.split(cv2.cvtColor(frame[132:], cv2.COLOR_BGR2HSV))
        blue = (h >= 91) & (h <= 102) & (s >= 90) & (v > 95)
        dark = v < 95
        rows = np.flatnonzero(blue[:,100:220].mean(1) > .65)
        stripe = np.flatnonzero(dark[:,80:240].mean(1) > .85)
        top = 132 + int(rows[0]) if len(rows) else 0
        bar = 132 + int(stripe[0]) if len(stripe) else 0
        edges = [np.flatnonzero(row) for row in blue[top-125:top-107]] if 155 <= top <= 164 else []
        centers = [(e[0]+e[-1])*.5 for e in edges if 145 <= len(e) <= 180]
        # Allow two pixels of edge/servo quantization only with both sides
        # visible on almost every row and a consistent patch centre.
        tolerance = 9 if len(centers)>=16 and np.ptp(centers)<=4 else 7
        clipped = (218 <= bar <= 224 and len(centers)>=12
                   and abs(np.median(centers)-center)<=tolerance and stripe[-1] == 107
                   and blue[bar-157:bar-144,94:224].mean() > .92
                   and dark[bar-130:,90:230].mean() > .97
                   and abs(int(dark[:,95:105].sum())-int(dark[:,215:225].sum())) <= 80)
        start = (139 <= top <= 164 and 45 <= bar-top <= 66
                 and dark[top-131:top-118,110:210].mean()<.025
                 and 14 <= len(stripe) <= 32 and stripe[-1]-stripe[0]+1 == len(stripe)
                 and blue[:65].mean() > .24 and dark[-6:,151:166].mean() > .85
                 and (clipped or (194 <= bar <= 212 and blue[-6:,95:125].mean() > .65
                                  and blue[-6:,190:220].mean() > .55))
                 and dark[bar-128,40:280].mean() > .9)
        clear = blue.mean() < .01 and dark.mean() < .02 and np.median(v) > 130
        return top, bar, bool(start), clear

    def aligned(self, frame):
        view = self._view(frame,getattr(self,'center',160.))
        return bool(view and view[2])

    def _advance(self, r, an, dt, frame):
        r.t += dt
        self.elapsed += dt
        view = self._view(frame,getattr(self,'center',160.))
        if (not view or not 0 < dt < .15 or not self.elapsed < 7.
                or self.phase not in ('ready','approach','offset') or r.state != 'follow'
                or r.finished or r.ex.departure is not self or r.ex.spur is not None
                or not 40.30 <= r.speed_mm_s <= 40.34 or not 0 <= r.odo <= self.pivot_at
                or r.cfg['follow']['base_speed'] != .3 or self.edge != 'E6' or self.side != 'left'
                or self.edge not in r.ex.allowed or r.ex.route != ['D08','N08','N06','J06','J07','N03']
                or r.ex.target != 'N03' or np.array_equal(frame, self.last)
                or any(f >= .06 for c,f in an.patch_fracs.items() if c != self.color)):
            return self._abort(r, 'guard')
        self.last = frame.copy()
        top, bar, start, clear = view
        if self.phase == 'ready':
            if not start or r.odo != 0. or self.count and abs(bar-self.bar) > 3:
                return self._abort(r, 'alignment')
            # The 20 mm transverse tape measured ~26 px at the original D08 pose.
            self.pivot_at = min(self.pivot_at, 258.-(bar-205)*20./26.)
            self.bar, self.top = bar, top
            self.count += 1
            if self.count < 3:
                return 0., 0.
            self.phase = 'approach'
        elif self.phase == 'approach':
            if (bar and not -4 <= bar-self.bar <= 20 or not bar and self.bar < 231
                    or top and not -4 <= top-self.top <= 20):
                return self._abort(r, 'reversal')
            self.bar = max(self.bar, bar)
            self.stalled_s = 0. if top > self.top else self.stalled_s + dt
            self.top = max(self.top, top)
            if not top:
                if self.top < 226 or not clear or r.odo < 30.:
                    return self._abort(r, 'lost')
                self.phase = 'offset'
            elif self.stalled_s > .9 or r.odo > 145.:
                return self._abort(r, 'stalled')
        if self.phase == 'offset':
            if not clear or top or bar:
                return self._abort(r, 'reappeared')
            self.absent += 1
            if r.odo + dt*r.speed_mm_s > self.pivot_at:
                if self.absent < 5:
                    return self._abort(r, 'exit')
                self.crossed = self.absent
                return self._pivot(r)
        return .3, .3
