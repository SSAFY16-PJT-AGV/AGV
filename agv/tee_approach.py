# -*- coding: utf-8 -*-
"""Local odometry for a T centred on a rectangular destination patch."""
import math

import numpy as np


def stem_width(an, measure, tracked, fallback):
    """Use clean longitudinal sections, never the width of the crossbar."""
    if measure.get("stem_width_px"):
        return measure["stem_width_px"]
    widths = []
    if tracked is not None:
        for spans in an.raw:
            if len(spans) == 1:
                a, b = spans[0]
                width = b-a+1
                if (.035*an.w < width < .26*an.w and a > 1 and b < an.w-2
                        and abs((a+b)/2.-tracked) < width):
                    widths.append(width)
    return float(np.median(widths)) if len(widths) >= 3 else fallback


def _shoulder(an, x, radius, bands, patch):
    """First solid rows of the accepted colour, in one strip beside the stem."""
    j = int(round(x))
    if j-radius < 0 or j+radius >= an.w:
        return None
    band = an.hsv[:, j-radius:j+radius+1]
    h, s, v = band[:, :, 0], band[:, :, 1], band[:, :, 2]
    mask = np.zeros_like(h, dtype=bool)
    for lo, hi in bands:
        mask |= (h >= lo) & (h <= hi)
    # The visit has already been confirmed. Track that hue across glare
    # without changing the patch detector's original route decision.
    present = (mask & (s >= .72*patch["s_min"]) & (v >= patch["v_min"])).mean(axis=1) >= .6
    n = max(3, int(.025*an.h))
    runs = np.flatnonzero(np.diff(np.r_[False, present, False])).reshape(-1, 2)
    for start, stop in runs:
        if stop-start >= n:
            return float(start)


class AxleApproach(object):
    """Measure the command travel between the tee and the patch's far edge.

    Only this leg uses the measured ratio. The nominal odometer, map fixes,
    departure calibration and the terminal tape-length checks stay separate.
    """
    def __init__(self, cfg, color, origin, ahead, width, pivot_in_place=False):
        self.patch = cfg["patch"]
        self.bands = self.patch["colors"][color]
        length = (self.patch.get("length_mm_by_color", {}).get(color)
                  or cfg["geom"]["tee_patch_length_mm"])
        self.half = .5*float(length)
        if not (math.isfinite(ahead) and .4*ahead <= self.half <= .9*ahead
                and width > 0 and math.isfinite(width)):
            raise ValueError("invalid tee patch geometry")
        self.origin, self.ahead, self.width = origin, ahead, width
        self.t = 0.
        self.last = None
        self.first_edge = self.watermark = None
        self.seen = 0
        self.progress = 0.
        self.still = 0.
        self.stop = self.ratio = None
        self.arc = 0.
        self.clear = 0
        self.pivot_in_place = pivot_in_place
        # A timed shelf pivot may start short of the axle reference. Keep
        # the camera calibration and the observed patch length unchanged.
        self.advance_mm = cfg["geom"].get("dock_turn_advance_mm", 0.) if pivot_in_place else 0.
        if (isinstance(self.advance_mm, bool) or not isinstance(self.advance_mm, (int, float))
                or not 0. <= self.advance_mm < ahead - self.half):
            raise ValueError("invalid shelf pivot advance")

    def track(self, detector, an, previous, side):
        # One row can narrow before the bar clears the other rows. Switch
        # only after both multi-row fits agree on the same stem twice.
        other = "right" if side == "left" else "left"
        if self.clear >= 2:
            return detector.approach_x(an, previous, other, self.width, clear=True)
        current = detector.approach_x(an, previous, side, self.width)
        alternate = detector.approach_x(an, previous, other, self.width, clear=True)
        agree = (current is not None and alternate is not None
                 and abs(current-alternate) <= .1*self.width)
        self.clear = self.clear+1 if agree else 0
        return alternate if self.clear >= 2 else current

    def update(self, an, odo, dt, x):
        self.t += dt
        travel = odo-self.origin
        if self.t > 5. or travel > 4.*self.ahead:
            return "approach_limit"
        # The edge must traverse both shoulders. A missing patch, a shadow
        # or an arm crossing one side cannot substitute for its passage.
        y = an.rows[an.ctrl_idx][0]
        edges = []
        for side in (-1, 1):
            observed = [_shoulder(an, x+side*k*self.width, max(2, int(.12*self.width)),
                                  self.bands, self.patch) for k in (.85, 1.18, 1.51)]
            valid = [z for z in observed if z is not None]
            edges.append(float(np.median(valid)) if valid else None)
        if self.stop is not None and edges == [None, None] and self.watermark >= .90*an.h:
            # The patch has passed below the image. Only the short, already
            # budgeted run to the axle remains, still under stem tracking.
            return None
        self.still += dt
        if (self.stop is not None or travel >= self.ahead) and self.still > .35:
            return "patch_progress_lost"
        if None not in edges and abs(edges[1]-edges[0]) < .16*an.h:
            edge = sum(edges)*.5
            if self.last is None:
                self.first_edge = self.watermark = edge
            else:
                old_y, old_odo = self.last
                if edge < old_y-.06*an.h or edge > old_y+.22*an.h:
                    return "patch_edge_jump"
                if self.stop is None and old_y < y <= edge:
                    if self.seen < 3 or self.progress < .12*an.h:
                        return "patch_edge_unconfirmed"
                    crossing = old_odo+(odo-old_odo)*(y-old_y)/(edge-old_y)
                    distance = crossing-self.origin
                    if not self.half/1.4 <= distance <= self.half/.25:
                        return "approach_scale"
                    self.ratio = self.half/distance
                    # Reserve a short forward component for the start of a
                    # slipping turn, never add it on top of the measured run.
                    remaining = self.ahead-self.half-self.advance_mm
                    self.arc = min(.06*self.ahead, .2*remaining)*max(0., 1.-self.ratio)
                    if self.pivot_in_place:
                        self.arc = 0.
                    self.stop = crossing+(remaining-self.arc)/self.ratio
                    if .9 <= self.ratio <= 1.1 and not self.pivot_in_place:
                        # Within the resolution of one frame, retain the
                        # geometrically projected axle position.
                        self.stop = self.origin+self.ahead
                        self.arc = 0.
                if edge-self.watermark >= .01*an.h:
                    self.watermark = edge
                    self.progress = edge-self.first_edge
                    self.still = 0.
            self.last = edge, odo
            self.seen += 1

        if travel >= self.ahead and self.progress < .05*an.h:
            return "patch_progress_lost"
        return None


class ReturnTrack(object):
    """Bound the final servo phase to a continuously observed incoming stripe.

    The stripe can enter clipped at the frame boundary. Follow its inner
    edge on four independent scan rows, in mirrored coordinates for right
    turns. Never reacquire a lost stripe after the search deadline.
    """
    def __init__(self):
        self.empty = 0.
        self.last = self.anchor = None
        self.count = 0
        self.ready = False
        self.still = 0.

    def outside_return(self, an, side):
        """A clipped incoming line plus a separate, short central fragment."""
        k = an.ctrl_idx
        if self.empty < .1 or k < 1 or k+1 >= len(an.raw_all):
            return False
        upper, middle, lower = an.raw_all[k-1:k+2]
        if len(upper) != 1 or len(middle) != 2 or not lower:
            return False
        # The central candidate must not extend to the row ahead of it.
        # Require actual tape on the expected side across all three rows.
        index = 0 if side == "left" else -1
        edge = [row[index] for row in (upper, middle, lower)]
        if side == "right":
            edge = [(an.w-1-b, an.w-1-a) for a, b in edge]
        return (all(a <= 1 and .025*an.w <= b-a+1 <= .20*an.w for a, b in edge)
                and max(b for a, b in edge)-min(b for a, b in edge) < .06*an.w)

    def _edge(self, an, side):
        k = an.ctrl_idx
        if an.dropped_sides or k < 1 or k+2 >= len(an.raw):
            return None
        edges = []
        for i, runs in enumerate(an.raw[k-1:k+3]):
            # A small clipped corner can enter behind a locked stripe.
            # Never remove a competing control or forward observation.
            if i >= 2 and self.ready and self.last is not None and len(runs) == 2:
                (a, b), (c, d) = runs
                if side == "right":
                    a, b, c, d = (an.w-1-x for x in (d, c, b, a))
                width = d-c+1
                if (a <= 1 and b-a+1 <= .35*width and c-b-1 >= width
                        and abs(d/an.w-self.last[i]) <= .035):
                    runs = runs[1:] if side == "left" else runs[:1]
            if len(runs) != 1:
                return None
            a, b = runs[0]
            if not .025*an.w <= b-a+1 <= .28*an.w:
                return None
            edges.append((b if side == "left" else an.w-1-a)/float(an.w))
        if max(edges)-min(edges) > .14 or edges[1] > .68:
            return None
        return edges

    @staticmethod
    def limit(deadline, extra):
        return deadline+min(4., .5*deadline, extra)

    def allow(self, an, p, dt, deadline, extra):
        late = p["t"] >= deadline
        if p["t"] >= self.limit(deadline, extra):
            return False
        if not p["away"] or self.empty < .1:
            self.empty = self.empty+dt if p["away"] and not an.raw[an.ctrl_idx] else 0.
            return not late
        edges = self._edge(an, p["side"])
        if edges is None or (self.last is not None and
                             any(not -.009 <= x-y <= .07 for x, y in zip(edges, self.last))):
            self.last = self.anchor = None
            self.ready = False
            return not late
        if self.last is None:
            if late or edges[1] > .35:
                return not late
            self.anchor = (p["t"], edges)
            self.count = 0
        if self.last is None or all(x > y for x,y in zip(edges,self.last)):
            self.still = 0.
        else:
            self.still += dt
        self.last = edges
        self.count += 1
        t, old = self.anchor
        elapsed = p["t"]-t
        if late and not self.ready:
            return False
        # Settling already commands zero. The normal pose/width validation
        # remains mandatory even if the previous frame was centred.
        if p["n"]:
            return True
        if self.still >= .2:
            self.ready = False
            self.last = None
            return not late
        if elapsed >= .15 and self.count >= 4 and min(x-y for x,y in zip(edges,old)) >= .012:
            self.anchor = (p["t"], edges)
            self.count = 0
            self.ready = True
        elif elapsed >= .3:
            self.ready = False
            self.last = None
            return not late
        return True
